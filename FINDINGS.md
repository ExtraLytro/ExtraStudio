# ExtraLytro — findings

Target hardware: **first-generation Lytro ("stick"/tube camera), model F01.** Zoran
ZR364246 "COACH" MIPS32-LE SoC, 1 GB DDR2, Samsung eMMC (8 GB on the test camera), Marvell
88W8787 Wi-Fi. Sensor Aptina MT9F001 (the name in the firmware), firmware crops to 3280x3280 @ 12-bit. Hexagonal
microlens array ~13.89 um pitch, ~10x10 angular samples per microlens.

Builds on the unlock from https://github.com/ea/lytro_unlock (client:
https://github.com/ea/lytroctrl). Unlock = SHA1(serial + " please") sent as
EXEC_CMD (class 0xC0, sub 0xFF) over Wi-Fi (TCP 10.100.1.1:5678) or USB (SCSI).

## Live hardware session (the test camera, fw 1.0a208 / v1.2.2)

First real-camera session. Everything below is verified on the device over Wi-Fi
(AP `lytro.camera.<nnn>`, camera at 10.100.1.1:5678).

- **Unlock works** with SHA1(serial + " please"); serial read correctly.
- **Inline Lua confirmed:** `rfilua3 print("sum",2+3)` -> `sum 5`,
  `print(_VERSION)` -> `Lua 5.1`, and `print(type(io),type(os))` -> `table table`.
  So Lua can read/write files on the camera — the persistence lever is real.
- **Filesystem:** `I:\` has `DCIM\`, `RTCERROR.LOG`, `CRASH000.LOG`, ~5.6 GB free.
  Captures live in `I:\DCIM\10xPHOTO\`.
- **Per-capture files** (e.g. IMG_0020): `.RAW` (16,137,600 B = 3280x3280x12-bit),
  `.JPG` (~3.3 MB processed), `.TXT` (~13 KB JSON metadata), `.128`/`.133`/`.048`
  thumbnails, `.INF`, `.STK`.

### Folder lists and battery (fw 1.0a208, 2027-01-01)
- **LOAD 0x03** with a folder path returns its full list, exact names and sizes (over USB:
  `C2 00 03`). Reply: u32 1, u32 n, then n records of u32 FAT attributes, u32 size, u32 offset of
  the name, then the names. Empty when the folder can't be opened. The test camera has 190 files
  on `C:`, among them 62 factory white images in `C:\T1CALIB`.
- **`rfibat` prints two charges:** `Battery at V volts (N%)` is what the camera's screen shows;
  `State of Charge: N%` is the gauge chip's, which still reads about 24% at the screen's 0%.

### Uploads and the event port over Wi-Fi (fw 1.0a208, 2027-01-01)
- **Native upload works:** LOAD 0x01 with its flag byte set to 1 opens a file for writing, 0xC5 writes
  chunks at a u32 offset, 0xC3 closes it. 77 KB took 1.8 s and read back identical. Each
  successful write answers with length 1, not the byte count, so only reading the file back shows a
  short write. Keep to `I:`: from the firmware code, creating or writing on `C:` asserts and reboots the camera.
- **A file stays open after a download or upload** until 0xC3, and the camera won't delete it before that.
- **Event port (TCP 5677)** works next to an open command connection (5678). `NewPictureAvailable`
  came 2.4-3.1 s after each of 5 shutter presses.
- **Closing the event connection drops the command connection** too, within 0.2 s (3 of 3 tries). Close
  it before opening a command connection, or after the last command.

### Download protocol bug FIXED (also affects upstream lytroctrl)
The `Read` command (0xC4/0x00) takes a **4-byte little-endian file offset at byte
15 of the frame**. lytroctrl (and our first cut) sent none, so every read returned
offset 0 and multi-chunk downloads came back as the first 65535-byte chunk
repeated N times (single-chunk files like the .TXT happened to work). Fixed in
`protocol.read_chunk(offset,size)` + `client._read_stream` (offset = bytes so far);
regression test in test_client. Downloads now byte-exact (verified: JPG 3292710,
RAW 16137600). `ContentLength` (0xC6/0x00) returns the true size. Note: a path with
the wrong backslash escaping returns `ContentLength=0` (file not found).

### Real microlens calibration (from IMG_0020.TXT, parsed by lfp_meta.py)
`devices.mla`: `tiling=hexUniformRowMajor`, `lensPitch=14 um`, `rotation=0.00331
rad`, `scaleFactor=(1.0, 1.0003)`, sub-pixel `sensorOffset`. `devices.sensor`:
`pixelPitch=1.4 um` -> **grid pitch = 10.000 px exactly**; `bitsPerPixel=12`;
`mosaic upperLeftPixel=b` -> **Bayer is BGGR** (decoder default GRBG must be
overridden for colour). Lens: f/1.9, focal 6.46 mm.

### Decode validated on real data
`rawfmt` msb packing confirmed (lsb shows column striping). With the metadata grid
(pitch 10, rotation 0.00331, hex, row_pitch 8.66) the grayscale centre view
reconstructs the real scene and shift-and-add refocus shifts the focal plane. The
earlier streaked decode was entirely the download bug, not grid error.

### Colour pipeline (from the capture metadata, parsed by lfp_meta.parse_color)
The grey-world decode looked flat; the metadata carries the camera's ISP:
`black=168`, `white=4095`, `whiteBalanceGain` (r 1.0 / g 1.043 / b 1.328),
`ccmRgbToSrgbArray` (3x3 RGB->sRGB), `gamma=0.4167`. Applying them (`color.py`:
linearize -> demosaic -> WB -> CCM -> auto-exposure -> gamma) matches the camera
JPG's tone. Order: black-subtract (pre-demosaic) -> demosaic BGGR -> WB -> CCM ->
exposure -> gamma. The grid origin is refined from the capture by FFT phase
demodulation (`calib_refine.py`, after Dansereau CVPR 2013). _Replaced 2026-12-08 by
folding onto one lattice cell; see ROADMAP.md._

### Capability verdict (room scene IMG_0020 + close-up IMG_0024)
- **Refocus** is the standout, and it only shines on **close-ups**: on IMG_0024
  (orange object / pens / speakers) the focal plane sweeps front->back clearly.
- **Colour** now matches the JPG, but our centre view is ~325 px and noisier (one
  angular sample of a dim, high-ISO raw; the CCM amplifies chroma noise). The
  JPG is the full-res processed frame — our value is refocus/depth, not a better
  flat photo.
- **Depth**: the ~1-2 px baseline means light-field depth is reliable only at
  edges / close range; Depth Anything v2 gives the clean dense depth and the
  light field confirms near/far. Metric fusion stays near pass-through even on
  close-ups. Matches the up-front research prediction.

### Backup (the test camera)
`scripts/backup.py` saved all 45 RAWs + most side-files (~797 MB,
`backups/<serial>/`). 7 small files (5 .TXT, 2 .JPG) failed on an ANSI-garbled
dir listing (parser fixed, d0b687c) and the camera-wide calibration/settings
timed out. Studio's "Back up everything" has since copied everything, including the
system files (2026-12-06, see ROADMAP.md).

## Firmware analysis — stock v1.2.2 (1.0a208-u.bin)

Downloaded from the Lytro Meltdown archive for **offline, data-only analysis**
(never executed). File: `firmware/stock/1.0a208-u.bin`, 14,681,005 bytes.

- **Header is plain JSON**, 640 bytes, then a flat payload.
  - `dataOffset: 640`, `dataSize: 14680256`, `fullBurn: false`, `model: "F01"`,
    `version: "1.0a208"` / `v1.2.2`, built 2013-09-04.
  - **No signature or hash field in the header.** The file ends with a plain, unkeyed
    SHA-1 of everything before it, which the updater checks (research repo, 2026-11-20).
    The same research found no fallback if a flash goes wrong, so never flash.
- **Payload = 9 ELF images** (MIPS32) mapped to fixed addresses. First two at
  file offset 0x940 and 0x2940 — 0x2940 is the bootloader stage ("2940.so").
  ELF here is used for memory mapping/loading, not Linux.

### Lua (verified from binary strings)
- Full **Lua 5.1.4 (PUC-Rio, 1994-2008)** interpreter is in the firmware.
- Standard libs present: io, string, table, math, debug, package, coroutine,
  loadfile, dofile, loadstring, require, collectgarbage. `popen` string appears.
  The `os` library isn't usable: `type(os)` printed `table` on the camera, but the image
  has no `os` functions, so scripts can't delete files.
  **`io` means a Lua chunk can write files on the camera.**
- `LUA_PATH` = `/?.lua;/usr/local/share/lua/5.1/?.lua;...` (POSIX-style paths).
- Monitor command help (exact args):
  - `rfilua [ <optionalScriptPath> ]` — Lua console, or run a script file
  - `rfilua2 <scriptPath>` — run a script file in the monitor thread
  - `rfilua3 <chunk>` (empty = start the thread) — **run an inline Lua chunk**
  - `rfiluagui` — runs `menu.lua`
- `menu.lua` is referenced, but no such script is on the test camera (`a:/lua/` is empty).
- The `autorun` hit was just a Windows `autorun.inf` on the USB mass-storage
  volume (opens "Download Lytro Desktop.htm") — **not** a camera-side autorun.

### Running code without flashing (preferred, reboot-recoverable)
- `rfilua3 <chunk>` — inline Lua. First test: `rfilua3 print(_VERSION)` → "Lua 5.1".
- `fc` ("Call a function"), `wl` (write 32-bit mem), `hmpoff` (disable mem
  protection) — native code from RAM via built-ins, no exploit, wiped on reboot.
- `dumpf` (dump memory to file) + `wl` — a way to materialise a file on storage.

### Exposure compensation and panorama (decompiled 2026-12-08)
Read from the research repo's Ghidra project (main image, elf_0002940), read-only.
- **`rfievcomp <ev>`** (`cmd_rfievcomp` 0x8013d154) parses a float, then
  `RfiIq::FUN_80022b64` (src/control/iq/RfiIq.c) saves `ExposureCompensation`
  in the settings DB (asserts on failure) **and** calls `FUN_800fb798`, which
  scales the value to a 0-32 step and passes it to the auto-exposure code
  (`FUN_805c6c84` → `FUN_805c78e4`). The DB value is otherwise read only by
  `FUN_8002312c` ← `FUN_80023208` ← `FUN_800688a4`, i.e. at startup. So writing
  the setting with `rfisetsettingex` does nothing until a reboot, while
  `rfievcomp` takes effect for the next shot (verified on hardware, see
  ROADMAP.md). One unit came out as about 1.5-2 real stops.
- **`passistcr` / `passistds` ("Panorama Assist") are stubs.** `passistcr` parses
  its 5 numbers, logs `MonitorPanoramaAssistEnable …` and calls `FUN_801270b4`,
  which only returns 0. `passistds` only logs. They sit in the Zoran SDK debug
  commands, and the firmware has no stitching or panorama format, so a
  panorama would have to be made on the PC.

## Recovery (important)
- **No non-JTAG recovery method is known.** No documented power-on button combo,
  USB recovery mode, or backup firmware bank.
- Relevant commands exist: `rfifwup` (update from file), `rfiunbrick` (clear the
  bricked flag), `jtag` (enable JTAG on mips/cop/arc), `reboot <config>`.
- Archived stock firmware (for re-flash-stock test / diffing) lives under
  optics.miloush.net .../Firefly/ ; final is 1.0a208-u.bin (have it).

## Dangerous monitor commands — client blocks these by default
About 80 commands: the full list, with the reason for each, is `BLOCKED` in
`extralytro/safety.py`. Studio's Console goes further and only accepts a short list of
commands that read.

## lytroctrl bugs noticed (reimplemented in our client)
- `utils.keep_alive` builds a `GetCameraInfoTransact` but never calls `.transact()`
  — it never actually sends, so it does not keep the camera awake.
- One socket shared across threads with no lock.
