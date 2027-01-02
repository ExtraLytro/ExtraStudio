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
  including the "Light field 3x" upscale and depth maps.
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

Starting takes a few seconds, longer with AI installed. On Windows and Linux a splash screen shows what is loading.

**Help → Licences** lists the open-source software inside the download, with its licences
and where to get its source code.

### Adding AI to the download

1. Choose **Settings → AI features…** (exporting a big or medium print with the
   built-in AI opens it too).
2. Check the graphics card, download size and folder it shows. To keep the files on
   another drive, click **Change…** first.
3. Click **Download and install**. When it finishes, the AI features work straight away.

| Hardware | Download | On disk |
|---|---|---|
| Windows, AMD Radeon RX 5000 or newer (ROCm) | 1.2 to 1.7 GB | 3.8 to 4.6 GB |
| Windows, NVIDIA GTX 16, RTX 20 or newer (CUDA) | 2.2 GB | 3.2 GB |
| Windows, older NVIDIA cards (CUDA 12.6) | 2.7 GB | 4.3 GB |
| Windows, Intel Arc (XPU) | 1.5 GB | 4.0 GB |
| Windows, anything else (processor only) | 170 MB | 0.6 GB |
| Linux, AMD Radeon RX 5000 or newer (ROCm) | 1.6 to 2.1 GB | 6.1 to 7.0 GB |
| Linux, NVIDIA GTX 16, RTX 20 or newer (CUDA) | 3.0 GB | 5.6 GB |
| Linux, older NVIDIA cards (CUDA 12.6) | 3.7 GB | 6.6 GB |
| Linux, anything else (processor only) | 255 MB | 0.8 GB |
| Mac with Apple silicon (macOS 14 or newer) | 181 MB | 0.7 GB |

Installing needs room for both the download and the unpacked files; the download is
deleted at the end. An Intel Mac can't use the AI features.

- **Cancelled, or the connection dropped?** Open the same window and click
  **Continue** or **Try again**. It carries on from where it stopped.
- **Is it safe?** The parts come from the Python Package Index (pypi.org), pytorch.org
  and, for Radeon cards, AMD (repo.amd.com). ExtraStudio knows the exact files it wants and throws away any whose
  checksum (SHA-256) is different. They have their makers' own licences, and the NVIDIA,
  AMD and Intel parts include closed-source libraries.
- **AMD graphics:** Radeon RX 5000 and newer, and the graphics in recent Ryzen processors.
  ExtraStudio needs AMD's own driver (Adrenalin on Windows) to recognise the card.
- **NVIDIA:** cards from the GTX 16 and RTX 20 series on need driver 580 or newer. With an
  older driver you're offered the CUDA 12.6 set, which works too.
- **Intel:** Arc cards, and Core Ultra processors with Arc graphics. On Linux this only
  works [from source](#from-source).
- **Updating from v0.1.0-alpha.1?** Its DirectML set is no longer supported, so AI runs on
  the processor until you install the new set. Radeon cards before the RX 5000 series and
  older Intel graphics now use the processor.
- **"Can't use your graphics card"** after installing means AI works but runs on the
  processor. Update the graphics driver, or choose another entry under **AI parts for**.
- **Remove:** click **Remove…** in the same window. If ExtraStudio is using the files,
  they're deleted the next time it starts.

**What has been tested:** on a Windows 11 PC with a Radeon RX 9070 XT, every AI feature runs on the graphics
card and gives the same results as the processor. The AI upscaling of earlier versions also worked on a laptop with a
Radeon RX 7700S, and a user reported the same for a laptop with an NVIDIA RTX 3050 Ti (4 GB).
The Windows Intel set installs and loads, but hasn't been tried on an Intel card. The Linux and Mac sets haven't been tried on real graphics hardware. Please [tell us](https://github.com/ExtraLytro/ExtraStudio/issues) how yours goes.

### From source

1. Install Python 3.12 from [python.org](https://www.python.org/downloads/). Newer
   versions can't use the AI packages.
2. On the project page choose **Code → Download ZIP** and unzip it.
3. Double-click **`setup.bat`** once. It creates a `.venv` folder and installs
   everything into it. Allow about 2.5 GB of disk space, or up to 8 GB with a graphics card.
4. Double-click **`run.bat`** from then on. (It runs setup by itself the first time.)

On Linux and macOS use `./setup.sh` and `./run.sh` instead. Linux also needs
Python's `venv` package (on Ubuntu, `python3.12-venv`).

Setup picks the AI packages that fit the machine:

| Hardware | AI runs on |
|---|---|
| NVIDIA GPU | the GPU (CUDA) |
| AMD Radeon RX 5000 or newer, recent Ryzen graphics | the GPU (ROCm) |
| Intel Arc, or Core Ultra with Arc graphics | the GPU (XPU) |
| Apple silicon | the GPU (MPS) |
| No usable GPU | the CPU, which is much slower |
| Intel Mac | not available; the rest of the app works |

If you changed your graphics card, or installed an earlier version of ExtraStudio, run
setup again: it replaces the AI packages that don't fit.

Options, typed in a terminal in the ExtraStudio folder:

- `.\setup.bat --no-ai` leaves the AI packages out. Run `.\setup.bat` later to add them.
- `.\setup.bat --cpu` installs AI but doesn't use the graphics card.

**The AI models** are separate from the packages. Each downloads by itself the first
time a feature needs it, and works offline after that:

| Feature | Model | Size | Stored in |
|---|---|---|---|
| AI-guessed depth (optional) | Depth Anything v2 Small | about 95 MB | `.cache/huggingface` in your user folder |
| Big and medium prints | Swin2SR 4x | about 47 MB | `.cache/huggingface` in your user folder |

**Is AI working?** The bottom right of the window shows the device in use. "Not installed" means the built-in AI
packages aren't there; an [external AI](#external-ai) works without them, and is shown there once it is set up. If a
GPU can't run a step, the app falls back to the CPU by itself. To choose the device yourself, use
**Settings → AI processing device**.

**If `run.bat` does nothing**, setup probably didn't finish: run `setup.bat` again
and read its last lines.

### Updating and removing

- **Update the download:** unpack the new version into a new folder and delete the
  old one. The AI parts are kept separately, so you don't need to fetch them again.
- **Update a source install:** download the new ZIP, or `git pull`, and run setup again.
- **Remove:** delete the ExtraStudio folder. AI parts and logs are in
  `.extralytro` in your user folder (AI parts are in the folder you chose, if you
  changed it). The AI models are in `.cache/huggingface`, which other AI programs may use too.
- **Used AI light field in version 0.4 or older?** Its models are no longer used. You can delete the
  `.extralytro/models` folder (up to 28 MB).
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

This has been tested on two cameras, both with firmware 1.0a208. Other firmware versions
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
  also drops Wi-Fi), and restores it when you close ExtraStudio.
- **Import selected / import all new**: each file is checked against its size on the
  camera, and an interrupted import carries on where it stopped. If
  the Wi-Fi link drops mid-download, it reconnects and retries. You can close ExtraStudio during an
  import: with "Import new photos" ticked, the photo that was cut short is finished the next time you
  connect. Import any others that were still waiting yourself.
- **Back up everything**: all photos, every log and crash file, and the camera's
  internal system files. Those include this camera's own calibration (white
  images, microlens calibration, hot pixels, device configs), about 1 GB, kept under
  `system\A`, `system\B` and `system\C` in the backup folder. It tells you if
  anything couldn't be read. Backups made with 0.3.0-alpha.1 or older miss most of
  the calibration: back up again into the same folder to add it.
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
  folder and starts it. Sending takes about a second over Wi-Fi and longer over USB. It keeps running
  after you disconnect; press MENU on the camera to stop a time-lapse.
- **Import from the camera's own shutter** (experimental, Wi-Fi only): with "Import
  new photos" ticked, pictures you take on the camera are imported too.

## Library

- One folder per photo with the untouched camera originals plus your settings.
- Imports camera backups, folders of RAW+TXT, and **old Lytro Desktop libraries
  (`.lfp`)**: raw light fields become fully editable; processed `-stk.lfp`
  files come in as focal stacks.
- Favourites, rename, search, batch export.
- **Previews show each photo as it opens in the editor**, in full detail. They're made in the
  background, up to a minute per photo and only once, while the Library tab is open and not busy.
  Until then you see the camera's own small preview. To stop it, switch off **Settings → Make sharper
  library previews in the background**; photos you open still get theirs.

## Edit

All edits are non-destructive and saved per photo.

- **Click anything to focus on it**, focus slider, aperture (depth of field),
  viewpoint shift (perspective), all-in-focus. Colour adjustments and picture exports
  keep the all-in-focus look; clicking the photo or moving a focus slider leaves it.
  Behind a close-up, all-in-focus can reach further back than the focus slider does.
- **Auto-focus** chooses the focus when you first open a photo. It prefers a clear subject up close over a
  detailed background. It can still miss small faces low in the picture, and anything much closer than the
  focus slider reaches. If it misses, click what you want sharp.
- **Live 3x**: refocus, aperture, viewpoint and all-in-focus at about 990×990 pixels, without AI. When you
  open a photo for the first time you see the normal view for about 20 seconds while its detail is worked out;
  you can already edit. It's kept with the photo (8 MB), so the next time it's there at once. While you drag a
  colour slider the picture is approximate, and the exact one follows when you stop. Focus
  merges stay at their normal size. Turn it off with the checkbox on the Focus tab.
- Colours and contrast like Lytro Desktop's. **Automatic white balance** works out the
  colour of the light from the photo, because the camera's own setting often comes out
  yellow or green. **Lytro contrast** sets how strong the look is: turn it down if a dim room gets
  too dark. The preset **Camera colours** switches both off. Photos you adjusted in a
  version before 0.3 keep the look you gave them; those adjusted in 0.3.0-alpha.1 change a little in
  brightness, colour, highlights and sharpness.
- Where a colour was too bright for the sensor (a red shirt in the sun, the glow of a candle), it is
  worked out from what is around it. That is an estimate; the preset **Camera colours** leaves it out.
- Match the camera's own JPG colours with one checkbox.
- Adjustments: exposure, temperature/tint, contrast, highlights/shadows,
  saturation/vibrance, sharpen, colour-noise reduction, vignette, grain, B&W,
  rotate/flip, presets.
- Depth map, measured by the light field: how far things shift between its views. The photo is used to
  tell surfaces apart, so stray measurements are outvoted by their neighbours, but no depth is made up. Grey
  means unsure: blank, dark or overexposed areas, and spots where the left, right, top and bottom views
  disagree. It works best close up; several metres away everything looks
  about equally far. With AI installed you can tick **Let AI guess it from the picture instead**: smooth,
  complete shapes, but Depth Anything v2 makes them up by looking at the flat picture. When much of a photo's
  depth is in doubt, the Depth tab suggests it; it never switches by itself. Your choice is kept with each photo.
- **What the AI's map is used for:** the overlay, depth exports (batch export too), and clicks on places the camera
  couldn't measure, such as a blank wall. For clicks it has to fit what was measured elsewhere in the photo; the
  Depth tab says whether it does. Everything else, such as Live 3x and all-in-focus, goes by the measured
  depth, because the AI's distances made it no better or worse.

**Why do photos look soft?** The sensor records about 3280×3280 pixels, but the camera
spends them on two things: where light lands and which direction it came from. Each spot
in the photo uses about 10×10 sensor pixels, which leaves a picture of about 330×330.
That is what makes refocusing possible, and it looks soft when it fills a window.
[Live 3x and exports](#upscaling) bring out more.

**Why does refocusing sometimes change little?** It shows best when something is close to
the camera and something else is far behind it. When everything is several metres away, it
all comes into focus at about the same setting, so there is little to choose between.

## Export

Each export keeps as much of the light field as the format allows. Living pictures, focus sweeps, wiggles
and stereo pairs use the live 3x detail. GIFs are limited to 660 pixels to keep them small; choose MP4 for
the full size.

| Export | Keeps |
|---|---|
| Picture (JPG / PNG / 16-bit TIFF) | chosen focus, or all-in-focus |
| Living picture (.html) | click-to-refocus, opens in any browser |
| JPEG with depth map | depth (Google depth-photo XMP) |
| Depth maps (16-bit PNG, float TIFF, plus a picture of how sure each spot is) | depth |
| Focus sweep / 3D wiggle (GIF, MP4) | focus / parallax as motion |
| Stereo pair + anaglyph | parallax |
| Raw `.lfp` | everything (Lytro Desktop 5, PlenoptiCam, MATLAB LF Toolbox) |
| Light-field package (.zip) | everything: originals, all sub-aperture views, focal stack, depth, settings |

## Upscaling

A first-generation Lytro photo has about 330×330 pixels per view. For exports, use the default,
**Light field 3x**. It puts every sensor pixel where it really saw the scene and undoes the blur of
the camera's tiny lenses. It keeps only detail that opposite sides of the main lens agree on, so noise
isn't turned into detail. A small built-in network then sharpens what is in focus. It learned only from
this camera's own sensor data, not from other pictures, and needs no AI install.

Pictures come out at about 990×990, though the real detail in them is lower: on test charts, about 430
lines across the picture against about 250 in the normal view. The first picture of a photo takes
roughly 20 seconds, later ones less. It also works with all-in-focus, where it helps the most. It
adds little at the smallest aperture, or for very close subjects (the slider's near end). Dim photos get a
clean-up of their own, but it can't undo blur from movement: use more light or a tripod where you can.
Photos from an earlier version are decoded again the first time you open them, about 20 seconds each.
**Preview in high quality (3x)** on the Focus tab shows it before you export.

**Live 3x** makes one such picture with everything in focus and uses it for every setting: its detail is blended in
where your focus is sharp, and moved by depth when you change the viewpoint. On simulated photos with a known answer,
refocusing this way was as accurate as a full 3x render, and changing the viewpoint was more accurate than upscaling the
views with AI. What a nearby object hides can't be known, so the edges around one can look slightly smeared from the side.

**Big print, about 4000×4000, with AI** enlarges the 3x picture further. The built-in AI (Swin2SR 4x) needs the AI parts
(in the download, see [Adding AI](#adding-ai-to-the-download)); an [external AI](#external-ai) doesn't. Edges and lettering come out crisper, but it can invent
fine texture: grain on stone may turn into squiggles, and skin and hair get smoother. Compare it with the 3x
picture before you print. Bright, sharp photos enlarge best. For one taken in very low light the Export tab warns you:
AI can turn its grain into rough edges, so the 3x picture is the safer choice.

**Medium print, about 2000×2000, with AI** is the same at half the width and height, for a smaller file. With the built-in
AI it takes as long.

For both, the AI gets the 3x picture at two thirds of its size. That hides a faint beaded pattern along some edges, which
AI would sharpen, and leaves it less to work on. What it returns is then resized without AI to the size you chose: a 4x
model makes about 2640×2640 of it, which a big print enlarges the rest of the way.

The built-in model downloads on first use; see [From source](#from-source).

Versions up to 0.4 also had an "AI light field 2x / 4x". It's gone: predicting sensor pixels hidden from both, the 3x
render beat the 2x on all 13 test photos. Photos you left in that view open in Live 3x with the same focus and viewpoint.

### External AI

Big and medium prints can be enlarged by the built-in AI on this computer (**Local**, the default) or by an AI upscaler
of your choice (**External**). External needs none of the AI parts above.

<img src="images/external-ai.png" alt="The External AI window set up for a Stable Diffusion web UI server at home, and the Export tab with Enlarge with set to External">

1. Choose **Settings → External AI…** and pick one:

   | The external AI is | Runs on | You need |
   |---|---|---|
   | A program on this computer | this computer | an upscaler that reads one picture file and writes another |
   | Stable Diffusion web UI or Forge | this computer, your network or the internet | the server, started with `--api` |
   | ComfyUI | this computer, your network or the internet | the server, with a model in `models/upscale_models` |
   | A cloud service: fal.ai or Replicate | **online** | your own account and key; the service charges you |

2. Fill in the rest (see below), click **Test**, then **Save**. Test sends a small pattern, not a photo.
3. On the Export tab, choose the size **Big print** or **Medium print**, then **Enlarge with: External**.

Pick a 4x model if you can. A picture that comes back in another size is resized without AI to the one you chose. Many
upscalers invent detail that wasn't in the photo. If yours fails, ExtraStudio says why and saves nothing. Refocusing and
the preview don't use it.

**A program.** The options filled in are for the free [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN/releases)
(`realesrgan-ncnn-vulkan`, for Windows, Linux and macOS). Unpack all of it, then pick the program with **Browse…**. For
other programs, change the options; `{input}` and `{output}` stand for the picture files. ExtraStudio can't tell what a
program does, or whether it sends photos online, so only choose one you trust.

**A server at home.** Fill in its address, click **Find upscalers** and choose one. A server on another computer also has to
be started with `--listen`. It then has no password by default, so let only your own network reach it. Photos sent to
ComfyUI go through its temporary folder, which it empties by itself.

**A server on the internet,** such as one on a rented computer. Tick **This server is on the internet**; its address must
start with `https://`. Whoever runs it can see your photos. Fill in **Sign-in** if it asks for one: `name:password` (as
with `--api-auth` in the web UI) or a token.

**A cloud service.** Each photo is sent over the internet and processed by an online AI model. Choose the service, paste
your key and tick the box to agree.

- **fal.ai** is asked not to keep the photo and to delete the result after an hour.
- **Replicate:** ExtraStudio deletes the uploaded photo when the picture is done. Replicate says it deletes the rest after
  an hour.

ExtraStudio can't check that they do.

**When photos go online,** the Export tab says so, and where to. You agree to it for one service or server at a time;
without that, internet addresses are refused.

**Keys and sign-ins** are stored encrypted for your account on Windows. On Linux and macOS you enter them again each time
you start ExtraStudio. To remove a key, clear it, choose **Off** and save.

**Not offered:** LM Studio and Claude, which look at pictures but don't make them, and ChatGPT, which draws the picture
again instead of enlarging it and can change faces and lettering.

## What's verified on real hardware

| Area | Verified? |
|---|---|
| Wi-Fi and USB: connect, unlock, list, download, backup | yes (fw 1.0a208) |
| Backup of every file on the camera's system drives | partly: the full file list over USB; not yet over Wi-Fi |
| Decode, colour, refocus, exports | yes, on real captures |
| Delete on camera, battery, free space, clock sync, keep-awake | yes |
| Remote capture, manual exposure, exposure and focus bracketing, zoom | yes |
| HDR and focus-bracket merges, dark frames | yes, on real brackets |
| Manual exposure over Wi-Fi | partly: bracket frames, but not a single manual shot (verified over USB) |
| Auto-rotate | yes, upside down and one sideways direction |
| Live view, motion-triggered capture | yes (Wi-Fi) |
| Reconnecting, and closing during an import | yes over Wi-Fi; closing during an import not yet over USB |
| On-camera scripts | **not yet**: sending one over Wi-Fi works, but none has been run from ExtraStudio |
| Import from the camera's own shutter (Wi-Fi only) | partly: one picture, which came in by itself |
| External AI for prints | **not yet** in this version: tested with stand-ins only. An earlier version by zmakis worked with a real web UI server on a home network; fal.ai and Replicate have only refused a wrong key |
| USB on PCs other than the development machine | yes, on two more Windows PCs (one of them a user's, with their own camera: connect, back up 72 photos and import) |

[ROADMAP.md](../ROADMAP.md) has the details, dates and test notes for each.

## Safety

The first-gen Lytro has no known way to recover from a bad firmware write short
of JTAG. ExtraStudio never installs or changes firmware, and its console
only accepts commands that read. The commands known to be dangerous are listed in
`extralytro/safety.py`.

## Reporting a problem

**Help → Open log folder** shows `studio.log`. Remove your camera's serial number
and your user name before sharing it. Nothing is sent automatically.
