# ExtraLytro Studio — roadmap and handoff notes

_Last updated 2026-11-20, at commit 680dfb3._ This is where the work stands and what
to do next. See [README.md](README.md) for features, and [FINDINGS.md](FINDINGS.md)
for the hardware notes.

## Status

Verified on the real camera (F01, serial <serial>, fw 1.0a208, over Wi-Fi):
connect and unlock, listing, import, backup, delete, battery, free space, clock
sync, keep-awake. Decoding, refocus, depth, exports and AI x2 upscaling were
verified on real captures.

Still to verify on the camera:
- **Auto-rotate for portrait shots.** No sideways photo exists yet. Take one held
  sideways and open it; if it comes out upside down, swap the 90/270 in
  `extralytro/lfp_meta.py: rotation_from_accel`.
- **New photos dated correctly** after the clock sync (Info tab should show today).
- **USB.** Untested. The CDBs follow martin-pr/lyli; Windows needs the app run as
  admin for SCSI pass-through.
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
