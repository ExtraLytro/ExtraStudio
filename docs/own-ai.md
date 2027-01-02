# Your own AI: what we changed in ExtraStudio

This branch lets people use an AI upscaler they already have, on their own computer or home network, from inside ExtraStudio. It is up to date with v0.5.0-alpha.1 (`main` at `3ec7afd`).

It is offered as an optional extra. Makis uses it in their own version of ExtraStudio. Use it, change it or leave it out, as you like. It is under ExtraStudio's own licence, GPL-3.0-or-later. Makis had the idea and tested it on Windows; Claude (Anthropic's AI) wrote the code.

## Why have it

- **Bigger pictures.** In our test the result had twice as many pixels each way, 1960 × 1960 instead of 981 × 981. That may help for big prints. We haven't printed any yet.
- **People choose the model.** They can use any upscaler that suits their photos.
- **It can grow with AI.** As better models come out, people can switch to them without waiting for ExtraStudio to change.
- **It uses hardware they already have,** such as a graphics card in another computer at home.
- **Photos stay at home.** ExtraStudio refuses AI servers on the internet.
- **It stays out of the way.** It is off until someone sets it up, and it needs no extra packages.

## What it does

- **Settings → Your own AI…** is a new window. You choose one of two kinds, test it, and save:
  - **A program** that reads one picture file and writes another, such as `realesrgan-ncnn-vulkan`.
  - **A server** with the AUTOMATIC1111 web API, started with `--api`. ExtraStudio can list its upscalers.
- **Export → Size → "Light field 3x + your own AI"** is a new choice. ExtraStudio makes its normal 3x picture, the user's AI enlarges it, and ExtraStudio saves the result.
- **Both places explain it in a sentence or two,** so people know what it is: the settings window, and the Export tab when that size is chosen.
- **The line at the bottom right of the window is clearer.** "AI: CPU (AI features need torch)" made Makis think the graphics card wasn't being used. It now says "Built-in AI: not installed", and adds "Your own AI: on" once that is set up.

It doesn't need torch or the AI parts. Refocusing, the preview, batch export and the other sizes work as before.

## Results

Tested on a Windows laptop with a first-generation Lytro photo, using this code on top of v0.4.0-alpha.1. With v0.5 on the same laptop, the export with the AI took about the same: 30.1 s and 26.4 s, of which 7.2 s and 2.8 s on the upscaler computer. The AI ran on a second computer at home (called "the upscaler computer" below): Makis's own older rig with two NVIDIA Titan V graphics cards, 12 GB each, which they use a lot to run several AI models locally. The chat models on it had no part in this test.

On its second Titan V it ran AUTOMATIC1111 v1.10.1 with the model R-ESRGAN 4x+ (Real-ESRGAN), set to enlarge 2x. That card is shared with the chat models, so times may vary. Nothing was sent over the internet.

| Export of the same photo | Size | First run | Second run |
|---|---|---|---|
| Light field 3x | 981 × 981 | 31.5 s | 20.6 s |
| Light field 3x + your own AI | 1960 × 1960 | 31.0 s | 26.7 s |
| of which the upscaler computer | | 7.1 s | 2.8 s |

- **It isn't faster.** The PC still makes the 3x picture first, and the AI step comes on top.
- **The gain is small.** The first photo looked slightly crisper, with some invented texture. On a second photo, Makis saw no better quality. It may help for big prints; for everyday pictures, plain 3x is enough.

Two photos are too few to judge every upscaler. The option lets people try their own.

## Making the 3x step faster

Most of the waiting is the 3x picture, which the processor makes. We looked at whether a graphics card could do it. Your ROADMAP says "Not built", and we came to the same view: moving only the two small networks would save 2 to 3 seconds at most and needs the AI parts, and moving everything means a second renderer to look after.

We found a simpler gain. numpy's own threads (OpenBLAS) compete with the threads ExtraStudio starts. With one numpy thread for each of ExtraStudio's, the picture is identical and comes sooner:

| On a 4-core Linux machine, made-up full-size photo | Before | After |
|---|---|---|
| The detail network | 3.3 s | 1.9 s |
| A 3x export at one focus, with the sensor already read | 6.9 s | 5.7 s |

The change is on its own branch, [`faster-3x`](https://github.com/zmakis/ExtraStudio/tree/faster-3x), made from v0.5 and separate from this one. It also raises the network's limit from 4 to 8 threads, which we couldn't measure. It hasn't been tried on Windows, on a real photo or on a processor with more cores, so please measure it on your PC first.

## Files

| File | Change |
|---|---|
| `studio/ownai.py` | New. Runs the program or asks the server, and checks the picture that comes back |
| `studio/ownai_dialog.py` | New. The settings window |
| `tests/test_ownai.py` | New. 9 tests with a stand-in program and a stand-in server |
| `studio/editor.py` | The new export size and its explanation. Opens the settings window if nothing is set up yet |
| `studio/app.py` | The new menu entry, and the clearer line at the bottom right |
| `extralytro/device.py` | The same wording in the **AI processing device** menu |
| `docs/USER_GUIDE.md`, `docs/DEVELOPING.md` | How to use it, and where the code is |

## Choices you may want to check

- **No model files are opened.** The user's own program or server runs the model, so the checksums in `modelfiles.py` still cover everything ExtraStudio loads itself.
- **Only local servers.** The server address must be on the same computer or a private network. Internet addresses and redirects are refused, and proxies are not used.
- **Programs run without a command shell.** They do run with the user's rights, and the window says so.
- **Bad results are refused.** If the AI fails or returns a black, smaller or stretched picture, ExtraStudio says why and saves nothing.
- **Closing is quick.** ExtraStudio stops the program, or stops waiting for the server, when it is closed.

## Try it

1. Get the branch and install it as usual. `setup.bat --no-ai` is enough.
2. Unpack [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN/releases) (`realesrgan-ncnn-vulkan`), or start AUTOMATIC1111 with `--api`. Add `--listen` if it is on another computer, and let only your home network reach it, because it has no password by default.
3. Open **Settings → Your own AI…**, fill it in, press **Test**, then **Save**.
4. Open a photo, go to **Export**, choose **Light field 3x + your own AI**, then **Export picture…**.

To run the tests:

```
.venv/Scripts/python tests/test_ownai.py
```

## Tested and not tested

- **Linux:** all 37 test files pass on this branch with v0.5, and `ruff check .` is clean. The real `realesrgan-ncnn-vulkan` enlarged a small picture 4x.
- **Windows:** with v0.5, all 9 new tests pass, and the settings window's **Test** button and the server exports above work. The rest of the test files were run only on Linux. Makis has used it on Windows with v0.5 and says it works pretty well.
- **One open question:** the earlier Windows test version, based on v0.4, closed unexpectedly once. Neither ExtraStudio's crash log nor Windows recorded a crash, so we don't know why.
- **Not tested:** macOS, Forge, a program (rather than a server) on Windows, and the packaged app.
- The feature sends nothing to the camera.

## Before merging

- The AI result can only be seen by exporting. There is no preview, and the live 3x view doesn't use it.
- It overlaps with your new **Big print** size, which also enlarges the 3x picture with AI. This one needs no AI parts and lets people choose the model; yours has nothing to set up once the AI parts are in.

## One suggestion

**Finding the exported picture.** Makis couldn't find it afterwards, because the save window opens in the user's main folder the first time and the "Exported" message disappears. An "Open folder" button after an export would help. This isn't in the branch.
