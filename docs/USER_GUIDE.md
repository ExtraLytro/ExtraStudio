# ExtraStudio user guide

The full reference for what ExtraStudio does and how. For the short version, see
the [README](../README.md). For hardware and protocol notes, see
[FINDINGS.md](../FINDINGS.md); for what's being worked on, [ROADMAP.md](../ROADMAP.md).

ExtraStudio supports the **first-generation Lytro** (the "stick" camera, model
F01). Support for the Lytro **Illum** is planned for when we can get hold of one
to test with.

## Install and run

There are two versions. They share the same library and settings, so you can switch
at any time.

- **The download** needs nothing else installed. It comes without AI, and can
  [add it for you](#adding-ai-to-the-download). Everything else works without it,
  including the "Light field 2x (no AI)" upscale and depth maps.
- **From source** installs AI during setup. It needs Python 3.12.

### The download

Get the file for your system from
[Releases](https://github.com/ExtraLytro/ExtraStudio/releases) and unpack all of it;
the program needs the files beside it.

| System | File | Start it with |
|---|---|---|
| Windows 10/11 | `ExtraStudio-Windows.zip` | `ExtraStudio.exe` |
| Linux | `ExtraStudio-Linux.tar.gz` | `./ExtraStudio/ExtraStudio` |
| macOS (Apple silicon) | `ExtraStudio-macOS.zip` | `ExtraStudio.app` |

The downloads aren't signed, so your system may stop them the first time. Only
continue if you got the file from the page above.

- **Windows** ("Windows protected your PC"): click **More info → Run anyway**.
- **macOS**: try to open it once, then go to **System Settings → Privacy & Security**
  and click **Open Anyway**.

**Help → Licences** lists the open-source software inside the download, with its licences
and where to get its source code.

### Adding AI to the download

1. Choose **Settings → AI features…** (picking an AI upscale on the Edit tab opens it
   too).
2. Check the graphics card, download size and folder it shows. To keep the files on
   another drive, click **Change…** first.
3. Click **Download and install**. When it finishes, the AI features work straight away.

| Hardware | Download | On disk |
|---|---|---|
| Windows, AMD or Intel graphics, or NVIDIA RTX 50 (DirectML) | 235 MB | 0.4 GB |
| Windows, other NVIDIA cards (CUDA) | 2.5 GB | 3.9 GB |
| Windows, no graphics card | 226 MB | 0.4 GB |
| Windows, NVIDIA RTX 50 (CUDA 12.8, experimental) | 2.8 GB | 4.4 GB |
| Linux, NVIDIA RTX 50 (CUDA 12.8, experimental) | 4.0 GB | 6.9 GB |
| Linux, other NVIDIA cards (CUDA) | 2.9 GB | 5.2 GB |
| Linux, anything else (processor only) | 228 MB | 0.7 GB |
| Mac with Apple silicon | 94 MB | 0.4 GB |

Installing needs room for both the download and the unpacked files; the download is
deleted at the end. An Intel Mac can't use the AI features.

- **Cancelled, or the connection dropped?** Open the same window and click
  **Continue** or **Try again**. It carries on from where it stopped.
- **Is it safe?** The parts come from the Python Package Index (pypi.org) and
  pytorch.org. ExtraStudio knows the exact files it wants and throws away any whose
  checksum (SHA-256) is different. They have their makers' own licences, and the NVIDIA
  and DirectML parts include closed-source libraries from NVIDIA and Microsoft.
- **NVIDIA RTX 50 cards** need a newer CUDA version than other NVIDIA cards, so they have
  their own entry under **AI parts for**: "NVIDIA RTX 50 (CUDA 12.8, experimental)". On
  Linux it's the recommended one. On Windows, DirectML is recommended, and CUDA 12.8 is
  there to try: it may be faster. It's called experimental because nobody has run it on
  an RTX 50 yet, so please
  [tell us](https://github.com/ExtraLytro/ExtraStudio/issues) how it goes.
- **"Can't use your graphics card"** after installing means AI works but runs on the
  processor. Update the graphics driver, or choose another entry under **AI parts for**.
- **Remove:** click **Remove…** in the same window. If ExtraStudio is using the files,
  they're deleted the next time it starts.

**What has been tested:** two Windows 11 PCs with AMD graphics, an RX 9070 XT and an
RX 7700S laptop, running on the graphics card (DirectML). On the RX 9070 XT PC the processor-only set works, and both NVIDIA
sets (the RTX 50 one too) install and load, but no NVIDIA card has been tried yet. On GitHub's
build machines, the Linux processor-only set and the Mac set (on an Apple GPU) install and
pass a short calculation, but the AI features themselves haven't been tried there. Intel
graphics and NVIDIA on Linux are untested.

### From source

1. Install Python 3.12 from [python.org](https://www.python.org/downloads/). Newer
   versions can't use the AI packages.
2. On the project page choose **Code → Download ZIP** and unzip it.
3. Double-click **`setup.bat`** once. It creates a `.venv` folder and installs
   everything into it. Allow about 2.5 GB of disk space, or more with an NVIDIA card.
4. Double-click **`run.bat`** from then on. (It runs setup by itself the first time.)

On Linux and macOS use `./setup.sh` and `./run.sh` instead. Linux also needs
Python's `venv` package (on Ubuntu, `python3.12-venv`).

Setup picks the AI packages that fit the machine:

| Hardware | AI runs on |
|---|---|
| NVIDIA RTX 50 card | the GPU: DirectML on Windows, CUDA 12.8 (experimental) on Linux |
| Other NVIDIA GPU | the GPU (CUDA) |
| Any other Windows GPU (AMD Radeon, Intel Arc or built-in) | the GPU (DirectML) |
| Apple silicon | the GPU (MPS) |
| No usable GPU | the CPU, which is much slower |
| Intel Mac | not available; the rest of the app works |

If you changed your graphics card, or set up an RTX 50 card with an earlier version, run
setup again: it replaces the AI packages that don't fit.

Options, typed in a terminal in the ExtraStudio folder:

- `.\setup.bat --no-ai` leaves the AI packages out. Run `.\setup.bat` later to add them.
- `.\setup.bat --cpu` installs AI but doesn't use the graphics card.
- `.\setup.bat --cuda` uses CUDA 12.8 instead of DirectML on an RTX 50 card (experimental).
  Run `.\setup.bat` without it to go back.

**The AI models** are separate from the packages. Each downloads by itself the first
time a feature needs it, and works offline after that:

| Feature | Model | Size | Stored in |
|---|---|---|---|
| Light-field upscale x2 or x4 | DistgSSR | 14 MB each | `.extralytro/models` in your user folder |
| AI-sharpened depth | Depth Anything v2 Small | about 95 MB | `.cache/huggingface` in your user folder |
| Extra image upscale | Swin2SR | downloads on first use | `.cache/huggingface` in your user folder |

**Is AI working?** The bottom right of the window shows the device in use. "Not
installed" (or "AI features need torch" in a source install) means the AI packages
aren't there. If a GPU can't run a
step, the app falls back to the CPU by itself. To choose the device yourself, use
**Settings → AI processing device**.

**If `run.bat` does nothing**, setup probably didn't finish: run `setup.bat` again
and read its last lines.

### Updating and removing

- **Update the download:** unpack the new version into a new folder and delete the
  old one. The AI parts are kept separately, so you don't need to fetch them again.
- **Update a source install:** download the new ZIP, or `git pull`, and run setup again.
- **Remove:** delete the ExtraStudio folder. AI parts, models and logs are in
  `.extralytro` in your user folder (AI parts are in the folder you chose, if you
  changed it).
- **Your photos** are separate, by default in `Pictures/ExtraLytro Library`. Updating
  or removing ExtraStudio doesn't touch them.

## Connecting the camera

- **USB** needs no driver and no admin rights. Windows sees the camera as a CD
  drive ("Lytro 8GB Camera"); ExtraStudio talks to it through that drive. A
  16 MB photo copies in about 2 seconds.
- **Wi-Fi**: turn on the camera's Wi-Fi and join its network (`lytro.camera.…`)
  from the PC. About 1.5 MB/s, so a photo takes around 10 seconds.
- **Auto** (the default) tries USB first, then Wi-Fi.

### Linux and macOS

Neither has been tried with a real camera yet.

- **Linux USB:** install the udev rule once so you don't need root, then unplug
  and replug the camera. If you use the download, get
  [the rule file](../tools/linux/60-extralytro.rules) first and use its path here:

      sudo cp tools/linux/60-extralytro.rules /etc/udev/rules.d/
      sudo udevadm control --reload && sudo udevadm trigger

- **macOS: Wi-Fi only.** macOS claims the camera as a disk, so ExtraStudio can't
  talk to it over USB.

### How ExtraStudio unlocks a stock camera

You don't need a modified camera. Lytro's own firmware already contains a command
console and remote controls, but keeps them locked. ExtraStudio unlocks them each
time it connects, over USB or Wi-Fi, with nothing for you to do:

1. It asks the camera for its serial number.
2. It adds the text ` please` (with the space) and works out the SHA-1 hash of the
   result. That hash is the camera's unlock code, so each camera has its own.
3. It sends the code to the camera, which then accepts the locked commands. The Camera
   tab shows **Connected (USB) — unlocked**, or the same with Wi-Fi.

**What it opens up:** the console commands behind much of the Camera tab, such as
listing photos, setting the clock, and taking pictures with manual exposure.

**What it doesn't do:** unlocking doesn't replace or patch the firmware, install
anything, or add new menus to the camera. It isn't a permanent change either:
ExtraStudio sends the code again on every connection. Some features you use afterwards
do change things on the camera, such as its clock; see [Camera tab](#camera-tab) and
[Safety](#safety).

This has been tested on one camera, with firmware 1.0a208. Other firmware versions
haven't been tried. Because the code comes from the serial number, remove the serial
from logs and screenshots before you share them.

The unlock was discovered by the [lytro_unlock](https://github.com/ea/lytro_unlock)
project, which explains how it was found.

## Camera tab

The buttons for taking, importing, deleting and backing up photos are along the top. The
exposure, time-lapse and lens settings are in the panel on the left. The first time you
connect a camera to a PC, ExtraStudio also reads its factory dark frame (16 MB), used to
repair hot pixels. A progress bar shows how far along it is, and it's only done once.

- Shows serial, firmware, battery and free space; browses photos using the
  camera's own small thumbnails; double-click for the camera's 12-slice refocus
  preview.
- **Sets the camera's clock** from the PC on connect. The F01's clock resets to
  2011 when it loses power, which dates new photos 2011.
- **Keeps the camera awake** while connected (pauses its idle power-off, which
  also drops Wi-Fi), and restores it when you disconnect.
- **Import selected / import all new**: each file is checked against its size on the
  camera, and an interrupted import carries on where it stopped. If
  the Wi-Fi link drops mid-download, it reconnects and retries.
- **Back up everything**: all photos, every log and crash file, and the camera's
  internal system files. Those include this camera's own calibration (white
  image, microlens calibration, hot pixels, device configs), kept under
  `system\A`, `system\B` and `system\C` in the backup folder.
- **Delete from camera**: only photos whose files are all in your library at the
  camera's sizes, with an identical `.TXT` (the photo's details).
- **Read-only settings browser** for the camera's settings database, with secrets
  hidden unless you ask.
- **Console**: a short list of read-only camera commands, such as `ver`, `dir` and
  `rfibat`. Everything else is refused.

### Shooting from the PC

- **Take a picture** over USB or Wi-Fi; it's imported automatically.
- **Exposure**: manual shutter (1/250–8 s) and ISO (80–800; the F01 adds no sensor
  gain above 800), EV compensation and the ND filter, using the camera's own
  manual mode for that shot only.
- **Exposure bracketing**: 3 or 5 shots, 1/3–2 EV apart, labelled as a set in the
  library. **Merge to HDR** turns a bracket into one refocusable high-dynamic-range
  light field.
- **Focus bracketing**: shots at several lens focus positions, including a macro
  mode for subjects touching the lens, merged into one light field with a much
  longer refocus range.
- **Remote zoom** slider.
- **Time-lapse**: interval capture with auto-import, using the Exposure settings.
- **Dark frames**: optionally shoots a dark frame after a picture (or a bracket or
  time-lapse) and subtracts it in decode, removing hot pixels and lifting shadows.
  Master dark frames can be built from many darks.
- **Live view** (experimental, Wi-Fi only: the camera streams it on its own
  network), with optional motion-triggered pictures.
- **On-camera scripts** (experimental, not yet tried on a real camera): sends a
  small time-lapse, focus-bracket or dark-frame program to the camera's `I:\LUA`
  folder and starts it. It keeps running after you disconnect; press MENU on the
  camera to stop a time-lapse.
- **Import from the camera's own shutter** (experimental, Wi-Fi only): with "Import
  new photos" ticked, pictures you take on the camera are imported too.

## Library

- One folder per photo with the untouched camera originals plus your settings.
- Imports camera backups, folders of RAW+TXT, and **old Lytro Desktop libraries
  (`.lfp`)**: raw light fields become fully editable; processed `-stk.lfp`
  files come in as focal stacks.
- Favourites, rename, search, batch export.

## Edit

All edits are non-destructive and saved per photo.

- **Click anything to focus on it**, focus slider, aperture (depth of field),
  viewpoint shift (perspective), all-in-focus.
- AI light-field upscaling (x2/x4), with refocus still working afterwards. In the
  download, [add the AI parts](#adding-ai-to-the-download) first.
- Match the camera's own JPG colours with one checkbox.
- Adjustments: exposure, temperature/tint, contrast, highlights/shadows,
  saturation/vibrance, sharpen, colour-noise reduction, vignette, grain, B&W,
  rotate/flip, presets.
- Depth map from the light field, sharpened with Depth Anything v2 when AI is
  installed.

## Export

Each export keeps as much of the light field as the format allows.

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

## Upscaling

In the download, AI upscaling needs the [AI parts](#adding-ai-to-the-download). Without
them, use "Light field 2x (no AI)".

The F01 resolves about 330×330 per view. The recommended method is
**AI light-field super-resolution x2** (DistgSSR, from BasicLFSR). It upscales
*every view of the light field* together, so refocus, viewpoint and depth keep
working at 654×654. Turn it on per photo with **Edit → Focus → Upscale the light
field**, or pick it in **Export → Size**. It takes about a minute per photo on a
Radeon RX 9070 XT (DirectML) and several minutes on the CPU, and the result is
cached. x4 adds resolution but also grain.

Other options:
- "x2 + Swin2SR 2x": an extra image upscale, for big prints (~1300 px).
- "Light field 2x (no AI)": fast, and needs no AI install.

The models download on first use; see [From source](#from-source).

## What's verified on real hardware

| Area | Verified? |
|---|---|
| Wi-Fi and USB: connect, unlock, list, download, backup | yes (fw 1.0a208) |
| Decode, colour, refocus, exports, AI x2 upscaling | yes, on real captures |
| Delete on camera, battery, free space, clock sync, keep-awake | yes |
| Remote capture, manual exposure, exposure and focus bracketing, zoom | yes |
| HDR and focus-bracket merges, dark frames | yes, on real brackets |
| Manual exposure over Wi-Fi | partly: bracket frames, but not a single manual shot (verified over USB) |
| Auto-rotate | yes, upside down and one sideways direction |
| Live view, motion-triggered capture | yes (Wi-Fi) |
| On-camera scripts | **not yet** |
| Import from the camera's own shutter | **not yet** |
| USB on PCs other than the development machine | yes, on one more Windows PC (connect and import) |

[ROADMAP.md](../ROADMAP.md) has the details, dates and test notes for each.

## Safety

The first-gen Lytro has no known way to recover from a bad firmware write short
of JTAG. ExtraStudio never installs or changes firmware, and its console
only accepts commands that read. The commands known to be dangerous are listed in
`extralytro/safety.py`.

## Reporting a problem

**Help → Open log folder** shows `studio.log`. Remove your camera's serial number
and your user name before sharing it. Nothing is sent automatically.
