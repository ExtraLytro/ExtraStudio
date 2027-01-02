# ExtraStudio

<img src="studio/assets/brand/github/extrastudio-banner.png" alt="ExtraStudio: the desktop studio for Lytro cameras">

[![Tests](https://github.com/ExtraLytro/ExtraStudio/actions/workflows/tests.yml/badge.svg)](https://github.com/ExtraLytro/ExtraStudio/actions/workflows/tests.yml)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18890/badge)](https://www.bestpractices.dev/projects/18890)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-E9A23B?style=flat-square)](LICENSE)
![Platform: Windows, Linux, macOS](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-15171A?style=flat-square)
![Python 3.12](https://img.shields.io/badge/python-3.12-15171A?style=flat-square&logo=python&logoColor=white)
![Camera: Lytro F01](https://img.shields.io/badge/camera-Lytro%20F01-15171A?style=flat-square)

**Get your photos off your Lytro camera, and do more with them than Lytro ever let you.**

Lytro is gone. Its desktop software no longer works and its online service shut
down, which left a lot of first-generation Lytro cameras holding photos nobody
could get to. ExtraStudio is a free, open-source app that brings them back:
plug the camera in, copy your photos off, and refocus them after the fact, just as
the camera promised.

<p align="center">
  <img src="docs/images/refocus-cat.gif" width="420" alt="A Lytro photo of a cat looking up at the camera, refocused after the shot from blurry to sharp and back">
  <br><sub>One Lytro photo, refocused after the shot in ExtraStudio.</sub>
</p>

Part of the ExtraLytro project, alongside the [ExtraLytro](https://github.com/ExtraLytro/ExtraLytro) research repo.

## What you can do

**Get your photos back.** Plug the camera in with its USB cable (no driver, no
admin rights) or connect over its Wi-Fi. ExtraStudio finds the photos, copies them
to your PC and checks that every file arrived complete. One click backs up the whole
camera, including all the calibration files that are unique to your unit.

**Open your old Lytro library.** Photos you saved with Lytro Desktop years ago
(`.lfp` files) open too, fully editable.

**Refocus after the shot.** Click anything in a photo to bring it into focus.
Change the depth of field, shift the viewpoint slightly, or make everything sharp
at once. Photos come out at about 330×330 pixels, because the camera uses most of its
sensor to record the direction of light. [Why they look soft](docs/USER_GUIDE.md#edit).

<img src="docs/images/edit-tab.jpg" alt="ExtraStudio's Edit tab: a cat looking up at the camera, with focus, aperture and viewpoint sliders beside it">

**Get more out of every photo.** The live view and exports go back to the raw
sensor data for detail the normal view can't show, at about 990×990 pixels and with no AI
to install. On 39 photos compared with Lytro Desktop 5, typical sharpness and colour strength
are now level with its pictures; it is still sharper in some, mostly very close subjects and dim
shots. Below, the same photos from version 0.2.0-alpha.1 and version 0.5.0-alpha.1, each at its best
without AI and with the same focus and default settings.

<img src="docs/images/quality-turtle.jpg" alt="Close-up of a small turtle figure in versions 0.2 and 0.5: the speckle is gone, the shirt's flowers are crisper and there is more contrast">

<img src="docs/images/quality-cat-face.jpg" alt="Close-up of a grey cat's face in versions 0.2 and 0.5: the yellow-green cast is gone, and the fur is grey with finer hairs showing">

<img src="docs/images/quality-cat.jpg" alt="The whole cat with everything in focus in versions 0.2 and 0.5: natural colours on the cat and the carpet, and more detail">

[How it works](docs/USER_GUIDE.md#upscaling).

**Refocus at full detail.** Photos open focused on what looks like the subject. Click
anything, or drag focus, aperture and viewpoint: the picture stays at that same 3x detail.
Colour, exposure, contrast and the usual adjustments are all there, and nothing you change touches the original.

**AI is optional.** Pictures and depth maps come from what the camera measured. If you like, AI can enlarge for
prints of about 2000×2000 or 4000×4000 pixels, or guess a smoother depth map from the picture. The enlarging can run on
your PC, on an [AI upscaler you already have](docs/USER_GUIDE.md#external-ai) at home, or at an online service.

**Your photos stay with you.** ExtraStudio sends a photo online only if you set up an online AI service or server
yourself, agree to it, and choose it for that export. It warns you each time.

**Share them in ways a normal photo can't.** Export a "living picture" web page
that anyone can click to refocus, a 3D wiggle GIF, a stereo pair, a photo with a
depth map, or a plain JPG.

**Shoot from your PC.** Take pictures remotely with full manual exposure, bracket
for HDR, bracket focus for a longer refocus range, zoom, and run time-lapses. Each
shot is imported automatically.

## Get started

> **Early alpha.** Testing so far means two cameras (both firmware 1.0a208) and three Windows PCs,
> and [some features haven't been tried on a camera yet](docs/USER_GUIDE.md#whats-verified-on-real-hardware). Back up your camera first, and please
> [report what breaks](https://github.com/ExtraLytro/ExtraStudio/issues).

There are two ways to install it. Both open the same library, so you can start with
the download and switch later.

| | Download | From source |
|---|---|---|
| Import, refocus, depth, editing, exports, shooting | yes | yes |
| AI-guessed depth maps and AI-enlarged prints | optional; the app adds it for you | yes |
| You need | nothing else | Python 3.12, and about 2.5 GB of disk space (more with an NVIDIA card) |

### The download

1. Get the file for your system from
   [Releases](https://github.com/ExtraLytro/ExtraStudio/releases) and unpack it.
2. Open the unpacked `ExtraStudio` folder and start **ExtraStudio**.

The downloads aren't signed yet, so Windows or macOS may warn you the first time.
The [user guide](docs/USER_GUIDE.md#the-download) explains what to do.

**For the AI features**, choose **Settings → AI features…**. ExtraStudio finds your
graphics card and shows what it would download. On Windows that's 1.2 to 1.7 GB
for AMD cards, 1.5 GB for Intel Arc and 2.2 to 2.7 GB for NVIDIA. Nothing is fetched
until you agree, and you can remove it again. For what has been tried on real cards, see
[what has been tested](docs/USER_GUIDE.md#adding-ai-to-the-download).

### From source

1. Install [Python 3.12](https://www.python.org/downloads/) on a Windows 10 or 11
   PC. Use 3.12, not a newer version: the AI packages need it.
2. Download this repository (**Code → Download ZIP**) and unzip it.
3. Double-click **`setup.bat`** once. It downloads everything, including the AI
   packages that suit your graphics card.
4. Double-click **`run.bat`** to start ExtraStudio from then on.

The AI models themselves download the first time you use each feature, so stay
online for that. On Linux or a Mac, run `./setup.sh` once and `./run.sh` after that.

### Connect the camera

Turn the camera on, plug it in, then open the **Camera** tab and click **Connect**.
ExtraStudio [unlocks a stock camera](docs/USER_GUIDE.md#how-extrastudio-unlocks-a-stock-camera)
by itself, without changing its firmware. Linux needs a one-time USB rule, and a Mac connects over Wi-Fi only; see the
[user guide](docs/USER_GUIDE.md#linux-and-macos).

## Is it safe for my camera?

Yes, as far as anyone can make it. ExtraStudio never touches the camera's firmware,
and adds no files to it unless you use the experimental on-camera scripts,
which put small files in its `I:\LUA` folder. The first-gen Lytro can't be recovered
if its firmware is damaged, so the commands known to do that are blocked, and the
Console only accepts a short list of commands that read. Also blocked are the
low-level storage commands that bypass the camera's filesystem: one of them stalled
the storage controller in testing (the camera recovered on its own, with nothing
lost).

## Which cameras?

The **first-generation Lytro** (the "stick" camera, model F01). Support for the
second Lytro camera, the **Illum**, is planned for when we can get hold of one to
test with.

Windows 10 and 11 are the main platforms and have been tested with the camera.
Linux and macOS builds exist and the automated tests run on both, but neither has
been tried with a real camera yet.

## Learn more

- [User guide](docs/USER_GUIDE.md): every feature in detail, export formats,
  upscaling, and what's been verified on real hardware
- [Developing](docs/DEVELOPING.md): code layout and tests
- [FINDINGS.md](FINDINGS.md): hardware and protocol notes
- [ROADMAP.md](ROADMAP.md): what's done, what's being tested, what's next

## How this was made

**Directed by a human, tested by a human, brought to life with
[Claude Code](https://claude.com/claude-code).** I could have written this by hand, but it
would have taken me years. I decide what gets built, Claude writes most of the code, and
I try it on my own Lytro. [zmakis](https://github.com/zmakis) contributed the external AI and a faster 3x
render, and tests on a second camera. The [user guide](docs/USER_GUIDE.md) says what has been verified on
real hardware.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for reporting bugs and sending changes, and
[SECURITY.md](SECURITY.md) for reporting security problems privately.

## Contact

Report bugs on [GitHub](https://github.com/ExtraLytro/ExtraStudio/issues). For anything
else, start a [discussion](https://github.com/ExtraLytro/ExtraStudio/discussions).

## License

Copyright © 2026 the ExtraLytro contributors.

ExtraStudio is free software: you can redistribute it and/or modify it under the
terms of the [GNU General Public License](LICENSE) as published by the Free
Software Foundation, either **version 3 of the License, or (at your option) any
later version** (GPL-3.0-or-later). It comes with no warranty.

ExtraStudio is an independent project. It isn't affiliated with or endorsed by Lytro, Inc. or its
successors. "Lytro" is used only to say which cameras it works with.

Every dependency is GPL-compatible: PySide6 is LGPL, FFmpeg GPL, torch BSD, transformers and
Swin2SR Apache-2.0. The download lists everything it contains under **Help → Licences**.

Builds on [lytro_unlock](https://github.com/ea/lytro_unlock) and
[lytroctrl](https://github.com/ea/lytroctrl) and
[Depth Anything v2](https://github.com/DepthAnything/Depth-Anything-V2).
