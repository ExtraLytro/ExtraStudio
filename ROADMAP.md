# ExtraLytro Studio — roadmap and handoff notes

_Last updated 2026-12-06._ This is where the work stands and what to do next. See
[README.md](README.md) for features, and [FINDINGS.md](FINDINGS.md) for the
hardware notes. The research repo `F:\ExtraLytro` has its own ROADMAP.md; the
items from it that belong in Studio are listed under "From the research roadmap".

## Status

Verified on the real camera (F01, serial <serial>, fw 1.0a208, over Wi-Fi):
connect and unlock, listing, import, backup, delete, battery, free space, clock
sync, keep-awake, **fast downloads**. Decoding, refocus, depth, exports and AI x2
upscaling were verified on real captures.

**Download speed (2026-11-21):** one 16 MB RAW, all copies byte-identical:

| Read size | Time | Speed |
|---|---|---|
| 64 KB (old) | 32.4 s | 0.50 MB/s |
| 256 KB | 14.1 s | 1.14 MB/s |
| **1 MB (new default)** | 10.8 s | 1.49 MB/s |
| 4 MB (cap) | 9.8 s | 1.65 MB/s |
| 16 MB (one read) | — | **hung the camera's network side**; it stopped answering, even to ping, until it was power-cycled. No harm after that. |

`extralytro/client.py` now reads 1 MB at a time and never asks for more than 4 MB
(`READ_CHUNK_MAX`). If a big read comes back empty or times out, it drops to 64 KB
for the rest of that connection. The companion app uses the same limits
(its commit 6ca6eb1).

**USB works (2026-12-06), with no driver and no admin.** Windows shows the camera
as a CD drive ("Lytro 8GB Camera", J: here). The camera's vendor SCSI commands go
through that drive with ordinary SCSI pass-through, as a normal user. Verified:
info, unlock, console commands (`rfibat`, `dir`, clock, free space), Lua, the full
photo list (58), thumbnails, and downloads. One 16 MB RAW took **2.2 s
(7.3 MB/s)**, about 5x Wi-Fi, byte-identical to the Wi-Fi copy. `extralytro/usb.py`
now looks only at CD drives (never physical disks), waits for the console prompt
(replies arrive late), reads Lua output after the prompt, and treats a length-0
reply as a missing file (the camera sends one stray 0x00 byte otherwise). Limits:
the chunk index is one byte, so a single USB download stops at 16 MiB. A RAW is
15.4 MiB. "Auto" connect tries USB first, then Wi-Fi.

**Backup now includes the per-unit calibration (2026-12-06).** "Back up
everything" copies the 73 A:/B:/C: system files the firmware names into
`system\<drive>\` (45 exist on <serial>). That covers the T1CALIB white image +
MLA calibration, the T2CALIB hot pixels, L50CALIB and the C:\DEVICES configs.
Verified over USB: all 41 calibration and config files match the research repo's
2026-12-06 backup byte for byte. The 4 that differ are files the camera rewrites
as it's used (FSCK.LOG, LENSODOMETER, STATE, USER). The old LOAD_CALIBRATION
`calibration.bin` request is disabled: it crashes and reboots the camera.

**Safety list** synced with the research repo (2026-12-06): about 50 more
commands are blocked or flagged, e.g. `rfical`, `lsccal`, `rfimcusetserno`,
`gpioset`, `shmoo`, the erase commands, and `cmdex` / `!script`, which would run
commands later without the safety check. Studio's console can't override a block.

Still to verify on the camera:
- **Auto-rotate for portrait shots.** No sideways photo exists yet. Take one held
  sideways and open it; if it comes out upside down, swap the 90/270 in
  `extralytro/lfp_meta.py: rotation_from_accel`.
- **New photos dated correctly** after the clock sync (Info tab should show today).
- **USB on other PCs.** Only tested on this Windows 11 machine as a normal user.
- **`.STK` after a USB shot.** IMG_0029 and IMG_0030 (shot over USB) have every
  file except `.STK`, the camera's 12-slice refocus preview. It may be rendered
  later in the viewfinder, which `rfiusb 1` leaves after 3 s. Studio uses the RAW,
  so only the camera-preview double-click is affected. Check whether a Wi-Fi shot
  gets one.

**Taking pictures over USB (2026-12-06).** `rficapture` only injects a press of
the shutter button. On USB the camera sits on its "USB connected" screen
(`RfiUiSleepModeUsbConnected`), which ignores the shutter, so the command was
logged but nothing was captured. In the firmware, `rfiusb 0` only switches the
screen back to the main viewfinder (`RfiUiViewModeEnterMain`) and doesn't touch
the USB stack, and `rfiusb 1` switches back. `capture.capture()` now does
`rfiusb 0` → wait 3 s → `rficapture` → `rfiusb 1` on USB. Verified: the USB link
stays up, the capture takes ~2.5 s, and the Camera tab's "Take a picture" shot
and imported IMG_0030.

**Live view is Wi-Fi only, by design:** the camera streams it as UDP multicast
on its own Wi-Fi network. The app now says to connect over Wi-Fi for it.

**USB in the app (2026-12-06):** Camera tab, Connection "Auto": connected over
USB in under 4 s (serial, battery, free space, clock synced), listed all 58
photos with thumbnails, imported 2 new photos ("Imported 2 photo(s)"), and
**Back up everything** finished: 58 captures, 1136.8 MB, about 6 minutes
(~3.2 MB/s overall; the many small files per photo each cost a round-trip). All
512 files that the research backup also has are byte-identical, apart from the
4 system files the camera keeps rewriting. The only new file is CRASH005.LOG,
from the RAM-loader test after that backup. No errors in the app log.
- **Live view.** Untested (UDP multicast H.264 via ffmpeg).

## Next: manual shooting (the user's chosen next group)

Console commands found in the firmware's own command table (help text quoted):

| Command | Help text | Use in Studio |
|---|---|---|
| `rfiexp` | "%f exposure microseconds — Set capture exposure" | manual shutter speed |
| `rfigain` | "%f gain — Set capture gain" | manual ISO |
| `rfievcomp` | "Sets exposure compensation" | EV +/- |
| `rfidumpae` | "Dumps COACH AE parameters" | show current auto-exposure |
| `rfitamron` | "<af/az/?> [pos] — Tell the tamron lens what to do" | focus / zoom position |
| `rfidarkframe` | "Enable dark frame" | noise-reference frames |
| `rficapture` | "Capture an image" | already used for tethered shots |
| `rfisettings <substr>` | "Print the settings DB matching substr" | read-only settings browser |
| `rfigetsetting <type> <key>` | (usage string in fw) | read one setting |

Each photo's `.TXT` already records what was used: `devices.shutter.frameExposureDuration`,
`devices.sensor.iso`, `devices.ndfilter.exposureBias`, `devices.lens.zoomStep/focusStep`,
and `modes.{creative,manualControls,exposureDurationMode,isoMode,ndFilterMode}`. The
camera has its own manual mode, so using its settings may be cleaner than raw
`rfiexp`/`rfigain`.

**Probe first (read-only), before building anything:**
1. `rfidumpae`, `rfisettings` (empty / "mode" / "iso" / "exp"), `rfitamron ?`. This
   gives the current values and setting keys.
2. Then test one manual shot: `rfiexp <µs>` + `rfigain <g>` + `rficapture`. Check
   the new `.TXT` shutter/ISO to confirm `rficapture` honours them. Note whether
   the values persist after a restart (they should be RAM-only).

Planned features, in order:
1. Manual exposure / ISO / EV controls next to "Take a picture" in the Camera tab.
2. Exposure bracketing, then merge into a refocusable HDR light field (merge the
   views before refocus).
3. Focus bracketing (`rfitamron af <pos>`) to extend the refocus range.
4. Remote zoom slider (`rfitamron az` or the existing `protocol.set_zoom`).
5. Time-lapse: interval capture plus auto-import, driven from Studio.
6. Dark frames (`rfidarkframe`) subtracted to clean low-light/high-ISO shots.
   For context, the user's newest photo was ISO 3200 at 1/35 s.

Nice to have:
- A read-only settings browser.
- A status message on the camera's screen via Lua `rfi.layer.*`.
- Remote button presses via `rfi.input.btn`.

## From the research roadmap (`F:\ExtraLytro\ROADMAP.md`)

The research roadmap's "Do now" and research items, and where they stand in Studio:

| Research item | In Studio |
|---|---|
| 1. `rfiidle 0` on connect | **Done** (680dfb3), verified |
| 2. Phone app | **Started** in its own repo, `F:\ExtraLytroCompanion` (Flutter, Android first, commit 171baf5). Not yet tested on the camera. |
| 3. On-camera automation: time-lapse, HDR and focus bracketing, motion trigger, dark frames | Mostly the manual-shooting plan above. Studio drives them from the PC; the phone app can launch the same scripts from `I:\lua\`. **Motion-triggered capture** is not in the plan yet. |
| 4. On-camera HUD: focus peaking, histogram, custom menu (`rfi.layer`, `rfi.inspect`, `rfi.input`) | "Nice to have" above. It belongs to the phone app or on-camera Lua more than to Studio. |
| 5. Faster transfer | **Done**: 1 MB reads, 3x faster (see Status) |
| 6. Persistent Wi-Fi: auto-join a home network via the settings DB | To do, after the settings probe. This would let Studio and the phone app reach the camera without switching networks. |
| 7. Map the settings DB | The read-only settings browser above is its first step |
| 8. Dark-frame / flat-field pipeline into decode and SR | Item 6 of the plan above. It also needs decode/SR support for dark-frame and flat-field correction. |
| 9. RE the `rfi.*` C bindings | Research only |
| 10–12. Custom firmware | Not for Studio |

The research repo's backup is complete (2026-12-06), and Studio's "Back up
everything" now does the same, including the system files (see Status).

USB opens up a research gate too: OPEN_FIRMWARE.md lists a **raw eMMC image**
as still missing, because it needs "a USB transport". The transport now works,
but the vendor commands found so far read files, not raw blocks. A raw image
still needs a block-level read command found in the firmware.

## Platforms and license

- **Windows only for now.** Mac and Linux support is deferred on purpose, to keep
  setup and support simple while features are still moving. When it is picked up:
  - Add `.sh` launchers next to `setup.bat` / `run.bat`.
  - Replace `os.startfile` (`studio/library_tab.py`) with `QDesktopServices.openUrl`.
  - Add a Linux udev rule for USB (VID 24cf, PID 00a1).
  - Expect macOS to be Wi-Fi only: the OS claims the camera as a storage device.
  - torch 2.4.1 (pinned for DirectML) has no Intel-Mac build, so AI on a Mac
    needs Apple silicon.
  - Packaged builds (PyInstaller via GitHub Actions) need a GitHub repo first. Keep
    torch out of the bundle (download it on first use), and don't bundle the
    Depth Anything Base/Large weights (CC-BY-NC).
- **License: planned GPL-3.0-or-later**, not yet applied. All dependencies are
  compatible: PySide6 is LGPL, torch BSD, transformers and Swin2SR Apache,
  DistgSSR MIT (keep its notice). Keep `firmware/` from the research repo private.

## Never use from Studio

These risk the hardware or the connection:
- `rfilenslambda`, `rfilensconv` (overwrite lens calibration)
- `rficharger w`, `rfimcu*`, `rfibat w*`, `rfibatwritedfi`
- `rfifsck`, `rfiwifimode off` (drops the link)
- general `rfisetsetting` writes, except for keys understood from a probe

The list in `extralytro/safety.py` already blocks the brick and erase commands.

## Hardware facts learned (all verified)

- **Shell paths:** the monitor shell keeps a current directory, so always use
  `I:\DCIM\...` paths.
- **Console chunk headers:** each READ_UART chunk starts with an 8-byte header
  (`01 00 00 00` + 4 bytes); strip it (`client.strip_uart_header`).
- **Debug messages:** firmware debug-log lines interleave mid-line in console
  output; `camops.clean_listing` removes them.
- **Camera files:**
  - `.JPG` is the raw 3280² honeycomb image, not a photo.
  - `.STK` holds 3 JPEG strips of 320×1280, i.e. 12 camera-rendered refocus slices.
  - `.128`/`.048` are YUYV thumbnails.
  - `.INF` is JSON.
- **Battery:** `rfibat` prints `State of Charge: N%`, `Voltage: V`, and `Vbus: d;`
  for USB power.
- **Clock:** `rfigettimestamp` gives `timestamp = <Unix s, UTC>`, and
  `rfisettimestamp <s>` sets it. The clock resets to 2011-01-01 when power is lost.
- **Idle:** `rfiidle 0/1` pauses or restores idle power-off (RAM only).

## Environment

- **Environment:** `.venv` is Python 3.12 + torch 2.4.1 + torch-directml. This is
  needed for the RX 9070 XT; transformers is pinned below 4.50 for torch 2.4.
- **Setup:** `setup.bat` picks CUDA / DirectML / MPS / CPU per machine.
- **Old venv:** `.venv-old-cpu` can be deleted.
- **AI weights:** in `~/.extralytro/models`. DistgSSR x2 takes about 60 s per photo
  on the 9070 XT, and results are cached per photo.
- **Research repo:** `F:\ExtraLytro` stays the research repo. The `extralytro/`
  package here was copied from it and has since diverged (usb, formats, camops,
  device, the listing fixes). Port fixes deliberately.
