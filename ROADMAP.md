# ExtraStudio — roadmap and handoff notes

_Last updated 2027-01-02; this is version 0.6.1-alpha.1, which adds cleaner AI prints, an AI depth choice kept per photo, auto-focus on nearer subjects and a splash screen to 0.6.0-alpha.1._ This is where the work stands and what to do next. See
[README.md](README.md) for features, and [FINDINGS.md](FINDINGS.md) for the
hardware notes. The research repo (ExtraLytro) has its own ROADMAP.md; the
items from it that belong in Studio are listed under "From the research roadmap".

## Status

Verified on the real camera (F01, fw 1.0a208, over Wi-Fi):
connect and unlock, listing, import, backup, delete, battery, free space, clock
sync, keep-awake, **fast downloads**, reconnecting, and closing during an import. Decoding,
refocus, depth and exports were verified on real captures.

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
`system\<drive>\` (45 exist on the test camera). That covers the T1CALIB white image +
MLA calibration, the T2CALIB hot pixels, L50CALIB and the C:\DEVICES configs.
Verified over USB: all 41 calibration and config files match the research repo's
2026-12-06 backup byte for byte. The 4 that differ are files the camera rewrites
as it's used (FSCK.LOG, LENSODOMETER, STATE, USER). The old LOAD_CALIBRATION
`calibration.bin` request is disabled: it crashes and reboots the camera.

**Backup was missing most of the calibration; fixed (2027-01-01).** The firmware's own
list of names covers only 21 of the 190 files on the test camera's `C:`. Backups
missed 61 of the 62 white images and the lens grid maps, about 1 GB. "Back up everything"
now asks the camera for its folder lists (LOAD 0x03) and copies every file on A:, B: and C:.
It says so when something couldn't be read. Checked over USB: 242 files listed in 0.8 s,
and the 155 names and sizes in `C:\T1CALIB` were all right. Not tried over Wi-Fi on a
real camera yet. Older backups need running again.

**Safety list** synced with the research repo (2026-12-06): about 50 more
commands are blocked or flagged, e.g. `rfical`, `lsccal`, `rfimcusetserno`,
`gpioset`, `shmoo`, the erase commands, and `cmdex` / `!script`, which would run
commands later without the safety check. Studio's console can't override a block.

**Verified 2026-12-08 (USB, 103PHOTO/IMG_0004-0013, test shots):**
- **Photo dates:** the clock was 27 s off (no sync needed) and IMG_0004's `.TXT`
  says 2026-12-08T06:42:34Z, today.
- **Auto-rotate:** upside down (USB port up) reads gravity on -y and shows
  upright at 180. Sideways (+x) came out upside down at 90, so the 90/270 in
  `lfp_meta.rotation_from_accel` were swapped; +x is now 270. Checked through
  the Camera tab's own jobs (`job_bracket` + `job_import`): the sideways frames
  103PHOTO/IMG_0017-0019 show upright in the Library.
- **Auto bracket follows compensation** (after the `rfievcomp` fix): Auto -1 EV,
  3 frames, 1 EV step → the metering frame 1/60 s ISO 698 (plain auto: ISO
  1276), then 1/121 s and 1/30 s at ISO 698; no journal left, settings restored.

**Bug found 2026-12-08: the Library mixes up photos when the camera reuses a
name.** Items are keyed only by `<folder>_<stem>`, and the camera hands out
`IMG_xxxx` numbers again after photos are deleted. Importing today's
103PHOTO/IMG_0004-0005 into the existing items from 2026-12-07 kept the old RAW
and previews (`fetch` skips files of the expected size, and every RAW is the
same size) but overwrote `.TXT`/`.JPG`/`.INF`. Repaired by hand: the original
`.TXT` (and IMG_0004's `.JPG`/`.INF`) came back from the copies in
`103PHOTO_IMG_0004_FOCUS`, matched by RAW sha1 and capture time; IMG_0005 has
no `.JPG`/`.INF` now. The same key also makes the Camera tab show reused names
as "in library", and `verified_locally` (delete from camera) compares sizes
against the wrong item.

**Fixed 2026-12-08** (`studio/library.py`, `studio/camera_tab.py`,
`tests/test_library.py`): the first photo with a camera name keeps
`<folder>_<stem>`; a different later one gets `<folder>_<stem>~<capture time>`
(e.g. `103PHOTO_IMG_0004~20261208T064234`).
- Import reads the camera's `.TXT` first and reuses an item only if its `.TXT`
  is byte-identical (so an interrupted import resumes), else makes a new one.
  "Import from a folder" does the same with the folder's `.TXT`.
- "In library" (`Library.holding`) means every file at the camera's size in one
  of that name's items. Delete needs that AND the camera's `.TXT` byte-identical
  to the library copy.
- `find()` returns the most recently imported item for a name (dark-frame
  pairing). Photos record their dark frame's folder (`dark_dir`).
- Merges (`_FOCUS`, `_HDR`) are named after their reference item's folder, so
  merging a reused name can't replace the older merge (which, as here, may hold
  the only copies of the older frames).
- Verified on the camera: the 11 reused names (IMG_0004-0014) were imported into
  new `~` items, and IMG_0015-0016 into plain ones. Every photo-specific file of
  the older items stayed byte-identical; the only changes were 2 `.INF` files the
  camera had rewritten, their `item.json`, and new `.STK` files. 19/19 camera photos
  now have an item whose `.TXT` matches the camera's byte for byte. Note: the
  camera adds `.STK` and rewrites `.INF` after a shot (in the viewfinder), so a
  photo imported before that shows as "not imported" until it's imported again,
  which only fetches those files.

Still to verify on the camera:
- **USB on other PCs.** Tested on this Windows 11 machine as a normal user, and on a
  second Windows PC (2026-12-27, packaged build: connect and import).
- **`.STK` after a USB shot: explained.** The camera builds `.STK` (its 12-slice
  refocus preview) in the background only while it is in the viewfinder: the
  console logs `RfiStackFileStore stored stack up to pass N` after `rfiusb 0`.
  `rfiusb 1` straight after a shot stops it, so USB shots lack `.STK` until the
  camera next spends time in the viewfinder (102PHOTO/IMG_0002 got its `.STK`
  during a later shot's viewfinder time; 0003–0006 have none yet). Studio uses
  the RAW, so only the camera-preview double-click is affected. Possible
  follow-up: a "build camera previews" action that sits in the viewfinder until
  the stack log stops.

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
- **Live view: works (2026-12-07, Wi-Fi, USB unplugged).** 128 x 128 frames at
  ~14 per second, starting 1.5-4 s after the enable; the fps argument makes no
  difference. ffmpeg repeats frames to fill its output rate (~75/s), so the
  reader now drops repeated JPEGs. A picture over Wi-Fi (2.5 s) leaves the
  stream running with one ~1 s gap.
- **Motion-triggered capture (2026-12-07):** Camera tab, under the live view,
  "Shoot when something moves" (sensitivity Low / Medium / High, max shots).
  `studio/motion.py` compares a 32 x 32 log-brightness thumbnail with a slowly
  learned background (so auto-exposure changes don't count), fires when 6% /
  2.5% / 1.2% of it changed for 3 frames in a row, then waits 5 s and relearns
  the scene, so something that arrives and stays gives one picture. Measured
  on the camera: a still scene peaks at 1.0% changed, a picture being taken at
  1.7%, a waved hand 5-28%; waves were caught every time and a 60 s still run
  with 2 pictures triggered nothing. The camera's file list is taken ahead of
  time (it takes ~6 s over Wi-Fi), so the press follows the trigger at once;
  a trigger in the ~6 s listing after a shot waits for it. Photos are imported
  with `"motion": {"index": n}`; test shots deleted.

### Live 3x and library previews (2027-01-01)

- **Live 3x** (`studio/live.py`, no AI): one 3x render with everything in focus serves every focus, aperture and
  viewpoint. Its detail is blended into the quick 1x view where the focus map is within 0.1 to 0.4 of the chosen
  focus, and moved by the focus map for another viewpoint. Made in the background when a photo opens, kept as
  `cache/live3x.npz` (8 MB). Bump `live.VERSION` whenever the 3x render changes.
- **Measured** on 12 simulated scenes with known truth (6 clean, 6 dim), mean error x1000. Parts in focus, clean: 1x 90.2,
  DistgSSR 2x 82.3, live 68.1, a full 3x render 67.6. Another viewpoint, clean: 91.7, 84.7, 73.2 (moving the detail;
  moving the whole picture, as built, is about 1% behind on clean scenes and 7% ahead on dim ones). It beat DistgSSR 2x on all 12.
  On three real photos it differs from the full render by 1 to 3 of 255 levels where sharp; the 1x view by 2 to 10.
- **Speed:** about 0.3 s per picture; the 1x view took 0.7 s before. Most of that was small blurs handed to threads
  (`direct._gauss`), now two matrix products with the same result. Auto-focus is measured on 4 threads (7.9 -> 4.8 s).
  Box blurs (`engine._box`) no longer add up every pixel of the box, and the sensor samples are read while the focus
  map is made: the first 3x picture of an opened photo took about 23 s and now 17 to 23 s, the same to rounding.
- **One numpy thread (2027-01-02, by zmakis, [#30](https://github.com/ExtraLytro/ExtraStudio/pull/30)):** the 3x networks use
  threads, and OpenBLAS started more in each. With one each, a full 3x render of two real photos went from 26.9 to 19.6 s
  and from 28.1 to 20.5 s (Windows, 16 logical processors), the same to rounding (1.5e-7). Opening a photo and auto-focus take as long as before.
  Not measured in the packaged app. On 14 real photos, at auto-focus and all in focus, 0.6.0-alpha.1 and 0.5.0-alpha.1 chose the same
  focus, and at most 25 of 2.9 million saved values differed, by 1 of 255 levels.
- **On the graphics card?** Not built. The time is spread over dozens of steps; only some seconds of the 3x render's 10 would
  go, once per photo, for a second copy of the renderer that only works with the AI install.
- **Exports:** living pictures, sweeps, wiggles and stereo pairs use it. Time-lapse videos still use the 1x view: a
  3x render per frame would take some 20 s each.
- **Library previews** come from the same picture as the photo opens in the editor, 512 px instead of the camera's own
  320 px or less. Made one at a time while the Library tab is showing, about 40 s each for a photo never opened, without keeping
  its decoded data. Bump `library.BEST` when renders look better.
- **AI light field removed** (DistgSSR 2x/4x, and upscaling photos when opened). On 13 photos with 8% of the sensor pixels
  hidden from both, the 3x render predicted them better than DistgSSR 2x on all 13. Its cached files (`enhanced_x*.npy`, some 60 MB and up)
  are deleted when a photo is opened. The code is in the git history and the research repo.
- **Big prints** use Swin2SR 4x instead of 2x, on the 3x picture. In simulation 2x added next to nothing; 4x agrees a
  little better with the true detail (0.910 against 0.903) at a slightly higher error, and invents texture. Hence the label.
- **Medium prints** (2x, about 2000x2000) beside the 4x ones.
- **The AI gets the 3x picture at 2/3 of its size** (2027-01-02, in 0.6.1-alpha.1; `upscale.enlarge`). The maintainer tried the 0.6.0 Windows download:
  opening and exporting worked, but the big print of a dim photo (ISO 3200, 1/16 s) had ragged edges. The 3x picture has more pixels than
  detail and a faint beaded pattern along some edges, which the AI sharpened. Tried on 9 photos and judged by eye on 6: 2/3 gave cleaner lines
  and removed most of the beads, at the cost of a little gravel texture; 1/2 smeared gravel and carpet; cutting noise first changed almost
  nothing; mixing the plain picture back in brought beads back. Not tried with an external AI; one that only does 2x may make softer big prints than before.
- **Warning for very dark photos** before an AI print: ISO 1600 or more, and brightened by more than 2 stops. Two of those 9 photos qualify (3.0
  and 4.0 stops); the rest needed 1.3 or less. How grainy a photo is can't decide it alone: 6 of the 9 counted as grainy.
- **External AI** (2027-01-02; `studio/ownai.py`, `cloudai.py`): big and medium prints can be enlarged by something other than Swin2SR.
  Begun by zmakis in [discussion 21](https://github.com/ExtraLytro/ExtraStudio/discussions/21). Local stays the default.

  | Kind | Tried for real? |
  |---|---|
  | A program (`realesrgan-ncnn-vulkan`) | by zmakis on Linux, before our changes |
  | Stable Diffusion web UI, Forge | web UI by zmakis on a home network, before our changes; Forge never |
  | ComfyUI (four of its own nodes, pictures in its temp folder) | no; written from its source |
  | The same servers on the internet (https, with a sign-in) | no |
  | fal.ai, Replicate (Real-ESRGAN, the user's own key) | both refused a wrong key; no picture yet |

  - There is no common format for online upscalers, so each is a small class in `cloudai.py`.
  - Consent is for one host, and the Export tab warns whenever it is used. Keys are encrypted with DPAPI on Windows and kept for the
    session only elsewhere.
  - **Looked at and left out** (2027-01-02): LM Studio and Claude take pictures in and give text back, by their docs. OpenAI's
    image models draw the picture again from a description instead of enlarging it, and stop at 2880x2880 for a square.
  - **Next:** a real export with each; key storage on macOS and Linux; what a photo costs at each service.
- **Depth maps are measured, not guessed.** AI depth (Depth Anything) is off unless ticked: it has clean outlines but
  makes up the shapes from the flat picture, and as a guide for the 3x picture it was worse than the light field's own on 9 of 13 photos.
  Scaled to the light field, it still put things at the wrong distance: the views disagreed there 2 to 11 times as much
  as at the focus map's distances on 3 close-ups.
  The measured map is now cleaned up by `extralytro/depthvote.py`: trusted measurements vote for nearby pixels that look alike
  in the photo. On 6 simulated scenes with known depth the error fell 21% (clean) and 8% (dim). Overexposed spots
  get no vote; where too little was measured, or it disagrees, the map is grey and `_depth_sure.png` says so. Using the
  AI's outlines as well as the photo's changed nothing. At several metres the map is still blotchy.
  Pictures still use the focus map itself.
- **Is the measured depth any good?** Depth is also measured from the left, right, top and bottom half of the views alone;
  where those differ by over 15% of the photo's depth it counts as unsure (`depthvote.doubt`). In simulation this catches more of the
  wrong spots than the vote count alone in every scene checked (76% against 60% in one), lamp glow included. Two halves that both reach all around make
  the same mistakes and caught only 4%. With 20% of the photo in doubt (`POOR`) the Depth tab suggests the AI's guess:
  12 of 12 good simulated maps were left alone, 7 of 12 poor ones caught, the misses mostly in scenes with a lot of depth. Costs 4 s.
- **The AI's depth map, where it helps** (2027-01-02, in 0.6.1-alpha.1). The choice is kept per photo (`ai_depth` in `edits.json`) and
  batch export follows it. Tried for more on all 133 test photos:
  - **Click-to-focus: built** (`LightField.guide`, `depth.anchor`). Well measured spots were hidden and their focus guessed from the surroundings, or from
    the AI's map fitted to the rest and pulled to the measured distances nearby. With a radius of 50 px hidden, on the 53 photos where the
    map agrees with the measured depth (correlation over 0.5, `GUIDE_AGREES`) the AI was closer on 44; mean error 0.062 against 0.102, off by more than 0.3
    in 4.5% against 11.9%. On all photos together it was no better on average, hence the limit. Used only where nothing was measured. Of the 113 photos
    where the app suggests AI, 38 pass the limit. The stand-in for today's clicks was the surroundings' focus, not the sharpness search itself.
  - **Live 3x: not built.** The centre view was moved to the outermost views, which the focus map never sees, and compared with them. On the 99 photos where the AI
    could be scaled, its map was worse on 89 (error 6.22 against 5.50). Used only where the measured one is unsure it was better on 49 of 99 and the same on average.
    On 12 simulated rooms that did help in dim ones (9 of 12) and not in clean ones, but the AI reads simulated rooms far better than real photos.
- **Own networks:** retrained on today's decode (71 photos), the sharpening one's error on hidden lenslets fell 10.2% instead of
  8.0% without its safety limits, but 3.3% against 2.9% with them, with no visible difference; 9 times bigger was no better. Kept as is. The dim one wasn't retrained.
- **Not done:** focus merges have no single sensor frame, so they keep the 1x view.

### All-in-focus, brightness and `.lfp` export (2026-12-31, in 0.4.0-alpha.1)

Found on a user's outdoor photo that Lytro Desktop rendered far better.

- **All-in-focus** (`focus_map` in `studio/engine.py`): sharpness was judged spot by spot, and the
  glow around bright sky passed for sharp detail, which smeared faces and trees. Single photos now
  choose the distance where the views agree, smoothed along surfaces. On the hidden-pixel measure a
  prototype beat the old way on 8 of 8 photos, and the final version on the 3 it was run on.
  Focus brackets still merge the old way.
- **Compared with Lytro Desktop 5** on 39 photos: 25 from 2015, mostly outdoors, run through it for this,
  and 14 room photos. Average difference from its pictures, 0.3.0-alpha.1 -> 0.4.0-alpha.1: 0.071 -> 0.047 and
  0.081 -> 0.050; closer on 29 of the 39. The settings below were fitted on largely the same photos.
- **Brightness** (`exposed` in `extralytro/look.py`): the automatic exposure is kept, except that it now
  has a floor and a ceiling: dull daylight gets brighter, photos taken in the dark stay darker. Photos with
  saved adjustments change too; the preset Camera colours does not.
- **Bright parts** (`SHOULDER`): sunlit gravel and sky keep their detail instead of turning white.
- **Crispness** (`direct.finish`): the detail was there but faint, at about 3/4 of Lytro's strength. Detail
  some 5 px wide is now sharpened everywhere, the finest still only where it is trusted. It now matches.
- **Fine detail**: the filter against dark specks is looser for clean photos, unchanged for grainy ones.
- **Depth maps were inverted**: larger is now nearer. This had also made AI depth ignore the camera's own.
- **Exported `.lfp`**: Lytro Desktop 5.0.1 refused them ("Truncated chunk") because of a wrong version
  number in each section. Fixed to match Lytro's own files; 25 exported photos have been imported
  and processed there. Raw files from a Lytro 5 library now keep their camera settings here.
- **Learned finishing step** (`extralytro/refine.py`, 0.5 million numbers, numpy only, no AI install): a small
  network trained on this camera's own photos. Whole lenslets are hidden and it is rewarded for predicting
  them, so it recovers recorded detail and has nothing to invent from (measured before the last rule below). On 13 photos it was not trained on, the error
  on hidden lenslets fell 8.0% below the 3x render's (which is itself 8.0% below the 1x picture), better on all
  13. It acts only on all-in-focus pictures and the in-focus parts of others, and where its change stands out from
  the grain. Without that last rule the gain is 10.7%, but flat areas and noisy photos turn grainy.
  Trained on 26 photos (16 from 2015, 10 of rooms), about 4 s more per picture; the training scripts are not in the repo yet.
  It frayed edges in photos where hardly any detail is confirmed (grainy ones, close-ups), so it now stays out
  of those (`CONFIRMED` in `direct.py`): 17 of the 39 get less of it or none, mostly room photos.
- **Colours** (`DARK`, `COLOUR` in `extralytro/look.py`): the typical colour was 0.82 of Lytro's strength (0.76 in
  0.3.0-alpha.1). Mostly the dark ones were weak, so there the contrast now works on each colour alone. Dark
  colours went from 0.74 to 0.90 of its strength, the rest is level with it; the colour error fell from 18.7
  to 17.6 (0.3.0-alpha.1: 21.1), closer on 37 of 39 photos, and colour grain hardly rose (1.29 -> 1.32, Lytro 1.00).
  A small boost on top stops where a colour would clip, so it keeps its hue.
- **Colour grain** (`_even_colour` in `extralytro/direct.py`): blotches 4-8 px wide passed the old 5 px colour blur,
  up to twice as strong as Lytro's in room photos. Colour differences no stronger than the photo's own colour noise are
  now flattened, size by size, brightness untouched; the old blur is gentler on the 3x render in return.
  Grain (2-16 px, flat parts) against Lytro's: 1.28 -> 0.55, below it on 39 of 39 photos (was 2). Colour error
  17.6 -> 17.2, lower on all 39. The price: in room photos the finest colour detail (about 4 px) at edges
  fell from 0.83 to 0.61 of Lytro's, part of which was grain both share; outdoors 0.91 -> 0.87. 0.2 s a picture.
- **Pale dark subjects** (`paleness`, `deepen` in `extralytro/look.py`): on two gravestones on sunlit grass nothing
  came out dark (darkest 5% at 0.39 and 0.43 of white, Lytro 0.14 and 0.21). Where that happens in good light and with a
  wide range of tones, the shadows are now pulled down: contrast in the stone up 1.7-2x, level with Lytro's, a touch lighter
  and without its green cast. Difference from its pictures 0.136 -> 0.075 and 0.124 -> 0.057. Of 86 photos
  80 are untouched, four change by less than 0.01. Only those two showed the problem, so the settings rest on them.
  Not for HDR merges or the preset Camera colours.
- **Tried for bright pink that fades to white, and dropped:** estimating the full red from unblown parts near by
  helped one photo a little and tinted whites in 12 others (limited to strong colours it left those alone, but the
  gain was too small for the code); not fading strong colours was worse on 17 of the 25 photos it touched. A
  correction per hue did not hold up on scenes left out of the fit. (A later version that only uses parts with the
  same green to blue works: see "Red full on the sensor" below.)
- **White balance:** a constant shift towards warmer light helped for a while, but once the other colour steps were
  in, it was itself the error. Without it, white squares on 83 checkerboards are more neutral (0.072 -> 0.051; the
  camera's own: 0.171) and the average colour error against Lytro's pictures is lower too (17.2 -> 16.3), though
  only 19 of the 39 photos got closer.
- **Warm lamps** (2700 K bulbs) left white doors pink. The camera's setting hardly moves for them, and white balance stayed
  near it; the line of lights also asked for too much blue there (`BLUEST`). Now it goes further when next to nothing is
  greyish near the camera's setting but much is further on (`LAMP`). Three white doors: 0.15 -> 0.04 off (ln); 78 sheets of
  white paper in other light unchanged (0.05). One warm sheet of paper is still missed: hardly anything in it looked grey.
- **Light blue glow around lamps:** red runs out first on the sensor there. It is now filled in up to the other two
  (`_refill`; only red: with all three, a bright pink shirt went pale).
- **Rings in dim photos** (camera with master dark frames): the decoder scaled each photo by its brightest pixel, taken to be
  saturation. In a dim one that was a hot pixel; once repaired, the views came out up to 5x too bright, no longer matched the
  sensor data and the 3x render drew rings. Fixed (decode version 6: photos are decoded again once when opened).
- **Outdoor blues and pinks** looked less rich than Lytro's (0.88, 0.77). It was white balance, not those colours: with
  the greys of both pictures matched they are at 0.95 and 0.91 with the right hue. Where the two differ most, Lytro
  turns grey gravestones teal, so it isn't followed there.
- **Picture's border:** two checks kept detail out of the outer pixels. One compares opposite halves of the lens, but
  near the border one half sees nothing (now the other pair decides); the other took the thinning samples for uneven
  coverage. Detail 9-15 px from the border: 0.81 -> 0.92 of Lytro's (39 photos). Letting the learned step run up to
  the border was dropped: it made up detail there.
- **Soft subjects at focus 0** (`off_zero` in `extralytro/direct.py`): there all pixels under a lens see the same spot, so
  the 3x render had nothing to add, and all-in-focus showed it most (a woven basket in a hallway). Those parts are now
  focused 0.07 beside it: a blur of a quarter lenslet, for real detail. Six photos with many such areas against
  Lytro's: agreement the same or slightly better, fine detail 0.58 -> 0.63 of its strength.
- **Hard, jagged edges in grainy photos:** the learned step and the finest sharpening get 30% of their strength there
  (`DIM`). Clean photos are as before. Limiting the overshoot next to edges everywhere was tried and dropped: it cost
  detail in clean photos, whose outlines are already fainter than Lytro's.
- **Purple haze in dim photos:** sensor values below black were cut to zero before averaging, which lifts shadows, blue
  and red most. They are now kept (`linearize`, `demosaic`); in simulated dim photos every colour is within about 1% of the truth.
  Lytro's own pictures have the same haze, so dim photos now differ *more* from them in colour, on purpose. Decode
  version 7: photos are decoded again once when opened.
- **Row and column noise** at full gain (`extralytro/linenoise.py`): half to two thirds of its variance is removed, measured
  from the dark pixels between lenslets. It was the faint grid on dark fur.
- **Dark frames:** a master at the same gain is now used up to 4x away in shutter time, its pattern scaled to what
  the photo shows. Full-gain photos without any dark frame get a typical black level per colour (`TYPICAL`),
  measured on one camera only.
- **Colour where the sensor can't tell** (`UNSURE` in `extralytro/look.py`): at full gain the black level is known to 1-2
  of 4096 levels, so the very darkest parts fade to grey instead of a guessed tint.
- **Learned clean-up for dim photos** (`refine.clean`, `dimlight.npz`, 1.9 MB, numpy only): trained on 75 well-lit photos of this
  camera, darkened and given its noise, with the untouched photo's picture as the answer. On 18 photos it never
  saw, the error fell from 0.041 to 0.035, lower on all 18. It firms up edges and texture; it hardly lowers
  grain in flat areas (2.34% -> 2.25%) and colour specks not at all. A second version trained harder on colour
  was no better. Off in clean photos. Training scripts are not in the repo yet.
- **Cool greens and pinkish skin in sunny photos** (`SUNNY`, `SURE`, `NEARER`, `COLOUR` in `extralytro/look.py`): the line of
  daylight colours white balance picks from was straight, and had too much blue at its sunny end. It now bends there, and
  in good light the camera's own setting counts for more when it says sun. Colours are 5% stronger. Against Lytro Desktop 5
  on 39 photos the colour error went from 18.9 to 17.6 (daylight 19.0 to 17.0, indoors unchanged), better on 17, worse on 4;
  on one of those 4 Lytro's own grass is blue-green. Chosen on the same photos; an earlier version of it, scored on
  photos left out of the choice, gave 17.9.
- **More contrast in leaves and grass** (`LEAVES`, `_leaves` in `extralytro/direct.py`): only green, uneven areas with confirmed
  detail; for the whole picture it made faces harsh. In 9 leafy photos detail 1.5-3 px wide is now 0.94-1.18 of Lytro's
  (0.90-1.13 before).
- **Red full on the sensor** (`_true_red` in `extralytro/look.py`): a pink shirt in the sun went white in its folds. Red is now
  worked out from parts nearby with the same green to blue where it wasn't full. On that photo, colour and brightness error
  where it changed fell by half against Lytro Desktop 5; folds are still a bit paler than Lytro's.
- **Glow around candles and lamps** (`_glow` in `extralytro/look.py`): where two colours are full it went plain white. It now
  takes 70% of the warmth of what is right beside it, if that is warm. Still weaker than Lytro's.
- **Texture of close things in clean photos** (`EVEN_NEAR` in `extralytro/direct.py`): at close focus the samples lie a little
  unevenly and all detail was refused there, so a wet orange cutting board went smooth. In clean photos nearer than focus
  0.4-0.6 more unevenness is let through; in simulated photos that lowers the error. The board's drops are back, its finest
  texture is still fainter than Lytro's, and its colour is more yellow.
- **Pink and grey clouds on pale walls in dim photos** (`_only_detail` in `extralytro/direct.py`): the learned clean-up above also
  shifted plain surfaces a little. A broad change now keeps the colour that was there, and plain surfaces stay as they were.
  Seen on 3 real photos of a pale wall; the simulated photos don't show it. On 18 of those, error goes from 0.0549 without the
  clean-up to 0.0493 (0.0488 before this fix). Training with large plain walls might get both.
- **Colour blotches in dark parts of dim photos** (`GUESS`, `WIDE`, `HARDER` in `extralytro/direct.py`): where colour noise is
  above 5-15% of the brightness, colour is now flattened up to 16 px wide (was 4) and harder. On 6 simulated dim photos the
  colour error in the darkest third fell from 1.97 to about 1.3, and a little at colour edges too. Bright photos are unchanged. The
  same for brightness gained nothing. Feeding Swin2SR a smaller picture, or twice, was hardly better for big prints.
- **All-in-focus reaches further out** (`FAR` in `studio/engine.py`): when over 1% of a photo is clearly stuck at the far end of the
  range, it now searches down to -4. Grass and flowers behind the bee come out instead of a blur. Other photos are
  untouched. Nearer than 1.5 gained nothing on the one sample that gets there. The learned step stays out beyond
  1.5 (`LEARNED_TO`): it drew lines along the border. The Focus slider and click-to-focus still stop at -1.5.
- **Streaks and swirls in far backgrounds of close-ups** (Lytro's bee sample; not in 0.3.0-alpha.1): beyond the focus
  range (1.5) the learned step drew the lens rows as detail, and specks of the focus map jumped to the other end. No detail is added
  there now (`BEYOND`), and the specks are put back. Found by running 11 samples from other cameras, which look better than in
  0.3.0-alpha.1. Lytro's own versions of four of them still have more contrast in the thistle, richer
  colour in the hyacinth and a patch of bee fur that is soft here.
- **Exports use the 3x render by default**, also in batch export. With the AI parts installed they used to default to
  "AI light field 2x", which starts from the small views: on 8 photos the 3x agreed better with Lytro's detail on
  all 8 and had less colour grain on the 7 where that was measured. "Big prints" now doubles the 3x picture.
- **darktable and RawTherapee** (both GPL 3, like this project): darktable's highlight repair ("opposed") changed
  nothing measurable on 28 photos with blown parts; its white balance detection was further off than ours
  (checkerboards 0.128 against 0.072, Lytro's pictures 0.144 against 0.097). Colour boost in Oklab was no better.
  RawTherapee's automatic white balance and darktable's AgX, sigmoid and filmic were only read about, not
  tried. No ready-made colour profile for this camera was found; each photo carries its own colour matrix.
- **DLSS and FSR 4** were looked into and don't fit: they need a game's motion vectors, depth and a stream of
  shifted frames. The 3x render already combines shifted views, from the lenslets.
- **Swin2SR** on top of the 3x render: 2x (faithful) adds a little crispness, 4x invents detail, also in faces.
- **Still behind Lytro Desktop:** the outermost 8 pixels or so are softer (0.6-0.75 of its detail); very bright pink is
  paler, and the glow around flames weaker. Its pictures have jagged edges around people, ours do not.
- **State at the end of this work** (39 photos against Lytro Desktop 5, medians, 0.3.0-alpha.1 -> 0.4.0-alpha.1): sharpness 0.64 -> 1.05
  of its, colour strength 0.70 -> 1.02, grain 0.73 -> 0.91, colour difference 19.5 -> 14.6, brightness difference
  60 -> 28. Lytro's is sharper on 14 of the 39, about half of them dim shots where much of its detail is noise. Mostly
  the same photos the settings were chosen on.
- **Light-field packages** now list the focal stack's focus values (`focal_stack_slopes`), which can go past `slope_range`.
- **Tried and dropped:** ignoring views that miss the picture's rim. Hidden-pixel error on 4 photos
  went up as often as down.

### High-quality render and colours (2026-12-30)

- **3x from the sensor pixels** (`extralytro/direct.py`), for previews, picture and depth-JPEG
  exports, all-in-focus and focus brackets. It replaces "Light field 2x" and a 2x solver that
  was tried and dropped: on 12 photos, with a tenth of the sensor pixels hidden and then predicted, it did
  better than that solver on all 12, in all-in-focus and at one focus (two of those near-ties).
- **Against AI 2x** (DistgSSR) it is a tie on the same measure: 6 photos, error against the 1x
  render 0.970 for this and 0.968 for the AI. The AI had seen the hidden pixels.
- **Colours** (`extralytro/look.py`): Lytro Desktop's contrast and corner brightening, measured from
  its pictures of 4 photos, and a white balance worked out from the photo. Checked on the white
  squares of 67 checkerboards: closer to white than the camera's setting on most.
  It may now go further from the camera's setting, for lamp light: on 33 checkerboards not used
  to choose that, the error fell from 0.125 to 0.081 (the camera's own: 0.192).
- **Dark specks** in noisy photos (a grey cat's fur) are mostly gone: detail now has to stand out
  further from the noise. Cost on 8 photos: at most 0.4% on the hidden-pixel measure.
- **Colour strength** is 10% lower and the 3x finishing a third gentler (fewer dotted edges). Lytro's
  room photos would take 20-30% less colour, but flowers and bees get worse below 10%, so it stops there.
  A looser speck filter keeps more wood grain but brings the specks back, so it was left alone.
- All-in-focus stays on for adjustments and exports until the focus or viewpoint changes.
- Fixed: a line of wrong colour at the picture's edge (refocusing wrapped the views around).
- **Known limits** (room brightness has since been improved, see above): a few dark marks remain in carpet;
  little to gain for very close subjects (focus above about 1.1), where Lytro Desktop
  is sharper; grass in the hyacinth sample is cooler than Lytro's;
  coloured specks inside water drops; all-in-focus of a focus bracket is still only enlarged.
- **Next, from [discussion 21](https://github.com/ExtraLytro/ExtraStudio/discussions/21) and our own tests:**
  - A wider focus range for close-ups: the background of the bee sample is sharpest at about -3.25,
    but the Focus slider stops at -1.5. Lytro Desktop can bring it into focus. (All-in-focus now reaches it, see above.)
  - Auto-focus missed near subjects in front of something textured (a face before plants, a toy before a
    kitchen), because it followed the most detail. It now prefers a clear near subject: one that fills a fair
    share of the picture with empty depth behind it (`near_subject` in `studio/engine.py`). Of 86 photos it
    changes two, both close-ups of a figure that were wrong; the rest stay as they were. On 80 composites (real
    heads pasted before real scenes) it gets 61 right, before 7. Clicking a smooth spot such as a cheek now
    follows the depth there: 8 of 640 such clicks miss, before 63.
    Still open: small heads low in the picture, subjects nearer than the Focus slider reaches, one report
    of too near, and the tester's own photos, which we have not seen.
    **Subjects at the near end of the slider (2027-01-02, in 0.6.1-alpha.1).** In 0.5.0 the tester's close-up of a person before plants still focused on
    the plants; they said the face only gets sharp near the slider's near end. Anything within 0.06 of that end was left out as too near.
    When more than 5% of the picture is stuck there, auto-focus now looks on to 3.0, and takes a subject up to 0.2 beyond the end: at 1.5 that
    is still close to sharp. On 133 photos one changes, by 0.01; none of them shows the fault. With softened subjects pasted into 6 real
    scenes at 1.5, 1.6 and 1.7, it gets 17 of 18 right, before 6; at 1.9 and 2.3 nothing changed. Looking further takes about a second, on 19 of
    the 133 photos. The tester still has to confirm it on theirs.
  - **Depth of smooth subjects:** the cleaned-up map of their two ceramic heads is mostly grey. Check that the AI map is offered for such photos.
  - **After an export,** an "Open folder" button: the tester couldn't find the saved picture.

### Splash screen (2027-01-02, in 0.6.1-alpha.1)

Starting takes several seconds, mostly for the AI parts, and showed nothing. `studio/splash.py` now shows what is loading, from
a process of its own so that loading can't make it stutter ([#33](https://github.com/ExtraLytro/ExtraStudio/pull/33)). If it fails or hangs, the app opens without it.

- It stays for about 2 seconds, so without the AI parts a fast PC opens the app a little later than before. Off on macOS,
  where it would add a second Dock icon.
- **Tried:** from source on Windows 11, and on Ubuntu 26.04 on virtual screens (X11 and Wayland). Packaged builds start and close on both.
  In the 0.6.1-alpha.1 Windows download the maintainer saw it work and the window load as normal.
- **Not tried:** a real Linux monitor, a PC without a graphics card, and the switch to a
  still picture on a slow PC.

## First alpha (2026-12-26)

- **Console:** Lua mode is gone and only commands that read are accepted
  (`safety.check_console`). Before, Lua's `rfi.monitor`, `repeat` and `rfisfc` could
  get a blocked command past the filter.
- **Logging:** `studio/applog.py`, Help → Open log folder, and a GitHub bug form.
- **Packaged builds** pass on GitHub for Windows, Linux and macOS. No AI in them.
- **Second PC (2026-12-27):** the Windows download connected over USB and imported
  photos. The first-connection dark frame looked stuck: its status text never cleared.
  Fixed, with a progress bar, but not yet tried on a camera. On-camera scripts and importing from the camera's own shutter are
  marked experimental until they've run on hardware.
- **AI in the packaged app: built 2026-12-26.** Settings → AI features… finds the
  graphics card, shows the download size, and fetches the matching parts after the user
  agrees (CUDA, ROCm, XPU, MPS or CPU, the same choice as `tools/install_deps.py`).
  - **New torch (2026-12-27):** torch 2.4.1 and transformers 4.49 had dozens of
    known vulnerabilities, and torch-directml was the only thing holding them back. DirectML
    is gone. Everything is on torch 2.15.0 and transformers 5: AMD through ROCm (AMD's own
    index), Intel Arc through XPU, NVIDIA through CUDA 13.2, or torch 2.14.1 with CUDA 12.6
    for older cards and drivers. Radeon cards before the RX 5000 and older Intel graphics
    lose GPU support.
    **Tested on the RX 9070 XT**, from source and with the packaged app's parts: DistgSSR,
    Swin2SR and Depth Anything match the old version's processor results. (DirectML's
    Swin2SR 4x didn't: it was badly wrong.) DistgSSR x2 takes about 20 s per photo, once
    MIOpen is off (see `device.py`). All five Windows sets install and load in the packaged
    app. The v0.2.0-alpha.1 download also works on a laptop with an RX 7700S (gfx1102): it
    picks that card, and AI upscaling runs. The Linux processor and Mac sets install and load
    on GitHub's machines. A user ran DistgSSR x2 on an RTX 3050 Ti Laptop (4 GB, CUDA)
    without trouble ([discussion 21](https://github.com/ExtraLytro/ExtraStudio/discussions/21)).
    **Not tried:** Intel cards, and Linux and Mac graphics hardware. The "Tested" notes below are about the old sets.
  - **Why in-process:** a frozen build loads torch 2.4.1, torch-directml, transformers and
    einops from an outside folder without trouble, next to the app's own numpy 2.5. A
    helper process or per-GPU archives would add upkeep and hosting for nothing. It needed
    the whole standard library, all of numpy and Pillow and their metadata in the bundle
    (6 MB more), and no partial `packaging`/`setuptools`.
  - **Tested:** on this PC (RX 9070 XT), packaged build with Python off the PATH: DirectML
    install, cancel, continue, use without a restart (DistgSSR, Depth Anything v2 Small,
    Swin2SR), removal. The processor-only set works too. The CUDA set downloads, verifies
    and loads, but only ran on the processor: there's no NVIDIA card here.
    The Build workflow installs the Linux processor-only and Mac sets and runs a short
    calculation (on the Apple GPU on the Mac), not the AI features.
  - **Still to do:** a real NVIDIA card (Windows and Linux), Intel graphics, and the AI
    features on a Mac. Never bundle Depth Anything Base/Large
    (CC-BY-NC).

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

**Probe results (2026-12-06, over USB).** `rfidumpae` prints nothing (also in
the viewfinder). `rfitamron ?` reports focus/zoom positions (617 / 973) and the
shutter and ND state. `rfisettings` (no argument) dumps the whole settings DB,
which holds the camera's **own manual mode**, so Studio uses that instead of raw
`rfiexp`/`rfigain`:

| Setting (file on flash) | Meaning, as measured |
|---|---|
| `EnableManualControls` (B:\USER.TXT) | manual shutter + ISO on/off |
| `ExposureManualValue` (B:\SETTINGS.TXT) | shutter in **seconds** (0.01 → 1/100 s in the `.TXT`) |
| `SensorGainManualValue` (B:\SETTINGS.TXT) | gain; **ISO = 50 × gain** (400 → ISO 20000, 4 → ISO 200, 8 → ISO 400) |
| `ExposureCompensation` | EV bias for auto exposure |
| `NDFilterManualOverrideEnabled` / `NDFilterManualEngaged` | ND filter auto / forced in / out. "In" verified: `.TXT` `ndFilterMode: manual`, ND bias 3.9 stops |

Command quirks (all seen on hardware; `extralytro/shooting.py` is the only code
that writes settings and allowlists these 6 keys):
- Read with `rfigetsetting x <Key>` → `<Key> : <value>`. `rfigetsettingex` treats
  its first word as the type, contrary to its help text.
- Write floats with `rfisetsettingex float`. Write bools with
  `rfisetsetting bool <Key> 0|1`: `rfisetsettingex bool` rejects every value form,
  and **`rfisetsettingex int` on a bool key adds a second, int-typed entry with
  the same name**. That happened once in testing; it was zeroed, only in RAM, and
  never reached flash (USER.TXT checked).
- Settings reach flash on UI mode changes (`rfiusb 0/1`), not on each write;
  `rfiresetsetting` doesn't trigger a save.
- Manual mode CAN be switched on (and shutter/ISO changed) inside the viewfinder:
  verified 2026-12-07 (auto shot → manual on → manual shot, 4.7 s apart). The
  earlier "ignored press" after switching was the idle-wake press below.
- An idle camera spends the first injected press waking the viewfinder (logs
  `BOOT: Entering main view mode`, no capture). A real shot logs `[CAPTURE POOL]`
  right away. `capture()` checks for that, presses once more if needed, and
  otherwise reports that the camera ignored the press, instead of "none detected".

**Done: manual exposure in the Camera tab (2026-12-06).** An "Exposure" box above
Actions offers Mode (Auto/Manual), Shutter (1/250–8 s), ISO (80–3200), Compensation
(±2 EV in 1/3 stops, auto only) and ND filter (Auto/In/Out). Choices are
remembered. Studio applies them for that one shot, waits for `Capture Done`, then
restores the camera's previous values before `rfiusb 1`, so the camera behaves as
before when used by hand. The original values are journaled to
`%LOCALAPPDATA%\<app>\pending_exposure_<serial>.json` and put back on the next
connect if a shot is interrupted. Plain Auto doesn't touch the settings at all.
Verified in the app over USB: Manual 1/30 s ISO 800 → imported 102PHOTO/IMG_0006
with `.TXT` 1/30 s, ISO 800, manual/manual; afterwards `EnableManualControls : 0`,
no journal left. Script-verified: 1/125 s ISO 400, auto +1 EV with ND in, and
flash (SETTINGS.TXT / USER.TXT) back to the originals after each shot.
- Not verified: a single manual shot **over Wi-Fi** (the manual frames of a bracket worked
  there on 2026-12-07; same code; the shot-started check and re-press
  are USB-only because the capture log is only verified there, and Wi-Fi waits
  up to 5 s for the capture to finish before restoring);
  **EV compensation does nothing as written (found 2026-12-08).** Writing
  `ExposureCompensation` with `rfisetsettingex` changes the setting but not the
  shot: auto, -1 and +1 EV in a bright scene all came out 1/60 s ISO 1276 with
  equally bright JPGs. The firmware only reads that setting at startup.
  `rfievcomp <ev>` saves it AND hands it to auto exposure at once (RfiIq.c, see
  FINDINGS.md), and works: measured against 0 (1/60 s ISO 1276), -1/3 → -0.74
  stops, -0.5 → -0.88, -1 → -1.96, -2 → -3.02, +1 → +1.77 (stopped by ISO 3200).
  So one camera "EV" is roughly 1.5-2 real stops here. The `.TXT` doesn't record
  it (no field changed except white balance). **Fixed:** `shooting._set` now
  sets and restores compensation with `rfievcomp`, and Studio's EV (real stops)
  is halved for the camera (`EV_PER_CAMERA_UNIT`). Verified through
  `capture()`, same scene: auto 1/60 s ISO 1276, -1 EV → ISO 698 (-0.87 stops),
  +1 EV → ISO 2433 (+0.93 stops); all six settings back to their originals.
- Seen once: right after an in-app USB shot + import, the next listing failed
  with `[Errno 121] SCSI pass-through failed` (Windows timeout, camera busy);
  "Refresh list" worked straight after. USB reads now retry twice on errno 121;
  commands that send data are never retried, so nothing can run twice.

**Done: exposure bracketing (2026-12-07).** Camera tab → Exposure → Bracket
(Off / 3 / 5 shots) and Bracket step (1/3, 2/3, 1, 2 EV); the button becomes
"Take a bracket (N shots)". All frames are shot in one viewfinder session, about
4–5 s apart (3 frames in ~19 s), order 0, −, +, −2, +2.
- **Manual:** frames shift the chosen shutter. When the shutter hits 1/250 s or
  8 s, the rest of the step goes into ISO (clamped 50–3200; the achieved EV is
  recorded).
- **Auto:** frame 1 is an auto shot (with any EV compensation / ND chosen) that
  meters the scene. Its shutter and **sensor gain** come from the console log
  (`GRS Exposure duration … us`, `Target Gain`), the ND state from
  `rfitamron ?`, and the other frames are manual shifts of that, with ND forced
  to match. The auto `.TXT` ISO is NOT used: it reads ~3× higher than 50 × gain
  (gain 15.88 → `.TXT` ISO 2430), which would have been ~1.6 stops off.
- **Verified on hardware:** script bracket 3 × 1 EV, RAW per-pixel ratios
  (black 168 subtracted, unclipped pixels) vs the metered auto frame:
  **−1.00 EV and +0.94 EV**. In the app: Auto, 3 shots, 1 EV → imported
  102PHOTO/IMG_0016–0018 (`.TXT`: auto 1/60 s; manual 1/120 s ISO 794; manual
  1/30 s ISO 794). The Library labels them "Bracket 1/3 · 0 EV" etc.
  (`item.json` → `bracket: {id, index, count, ev, exposure}`); settings restored.
- Library thumbnails are auto-levelled, so bracket frames look alike there; the
  RAWs differ as measured.
- **Auto bracketing over Wi-Fi verified 2026-12-07** (USB unplugged): the
  metering is read from the console over Wi-Fi (1/16 s, ISO 794, ND out), and
  the -1/+1 EV frames followed (104PHOTO/IMG_0004-0006); transfers ~1.4 MB/s.
- Not verified: a scene bright enough for auto to use the ND filter.

**Done: HDR light fields from a bracket (2026-12-07).** Library → right-click
any frame of a bracket → "Merge to HDR" (the whole set is used, 0 EV frame as
reference). The result is a new Library item that refocuses like any photo.
- Merge is on the **Bayer data before demosaic** (`extralytro/hdr.py`): frames
  normalised to 0–1 (black 168, white 4095), each frame's exposure ratio
  **measured from the data** (pixels well exposed in the reference, unclipped in
  the other; ratio of sums), falling back to the `.TXT` shutter/ISO/ND only when
  nothing is measurable. Weighted average with a hat weight × ratio; pixels
  clipped in every frame take the darkest frame.
- Stored as `<stem>_HDR.NPY` (float16 linear sensor data), a copy of the
  reference `.TXT`, and `.GRID.json` with the reference RAW's refined lenslet
  grid origin. `item.json` → `hdr: {sources, ev, ratio_source, added_stops}`.
- Display: exposure from the reference's auto exposure (on values clipped to
  1), and highlights above 1 compressed with a smooth roll-off (`color.rolloff`)
  instead of clipped.
- **Verified:** 102PHOTO/IMG_0016–0018 → "IMG_0016 HDR (3 frames, +2.0 stops)",
  measured −0.99 / +1.00 EV; opens in the editor, refocus and all-in-focus work,
  mid-tones match the reference (exposure 1.35 vs 1.36), the lamp keeps its
  gradient instead of clipping.
- Two bugs found on the way, both fixed: `demosaic` divided by the frame maximum
  (made the HDR ~0.5× dark — now `normalize=False` for HDR); and the lenslet grid
  refinement landed up to 2 px apart on different frames of the same dim scene,
  so the HDR now reuses the reference frame's grid.
- HDR items can't be saved as `.lfp` (no RAW); packages include the `.NPY`.

**Fixed: lenslet grid origin (2026-12-08).** The old `calib_refine` (Fourier
phase of |raw − local mean|) was wrong on *every* photo, not just dim ones: on
the 64 library photos from the test camera it landed anywhere within ~5 px, and often
put the "centre" view between lenslets — the edge views came out 1.1–1.8× brighter
than the centre view, which shows as stripes, a magenta cast and washed-out
colour. The rectified signal peaks on both discs and gaps, so its phase is
ambiguous.
- New method: **fold** the frame onto one lattice cell (each pixel divided by its
  local mean, Bayer channels balanced, binned by its position in the cell) and
  take the centroid of the bright disc. A split-half check (two halves of the
  window must agree within 1.5 px; noise disagrees by ~9 px) and a minimum
  contrast of 1.6 (real frames ≥ 2.1, noise ~1.4) fall back to the
  metadata grid on frames with no lenslet pattern.
- Measured on all 64 photos: the real centres sit at a **constant offset from the
  metadata origin, dy +2.66 px, dx −0.14 px** (spread ~0.1 px, dim scenes
  included). Across the frame the offset is uniform to within ~0.5 px (a slight
  dx tilt, ≈ +0.8 px over the full width — a tiny pitch/scale error not yet
  corrected).
- With it the centre view is the brightest (edge/centre ≈ 0.5, as vignetting
  predicts) and the stripes and magenta cast are gone (checked side by side on
  a bright outdoor, an indoor and the dim HDR scene). ~0.4 s per photo.
- Cached light fields carry a decoder version (`pipeline.DECODE_VERSION = 2`)
  and are rebuilt on next open; cached AI upscales of the old decode are deleted
  then (re-run "Upscale" if you used it). HDR `.GRID.json` sidecars now record
  `"method": "fold"`; older ones are ignored (now `"fold-pupil"`, see below).
- Residual across the frame, fitted per photo from 3×3 folds (64 photos):
  x scale +0.20 px per 1000 px (std 0.09), y scale ≈ 0 (std 0.13), rotation
  ≈ 0.08 mrad.
- **Fixed (2026-12-07): the lenslet pitch is magnified by the exit pupil.** The
  lenslet images are projections of the exit pupil through the MLA, which sits
  `mla.sensorOffset.z` = 25 µm above the sensor, so their spacing is the lens
  pitch × (1 + z / `lens.exitPupilOffset.z`), both in every photo's metadata.
  This reproduces the factory `MLACALIBRATION.TXT` x step at every zoom/focus
  position to 0.05 per mille (9.9996–10.008 px for pupils from infinity to
  29 mm). Refitting 97 frames: the x scale residual went from +0.27 ± 0.21 to
  +0.01 ± 0.10 px per 1000 px (it had correlated 0.87 with the predicted
  magnification); y went from +0.09 ± 0.26 to −0.16 ± 0.15 and no longer
  follows the magnification. The constant −0.16 is the metadata y scale
  (1.0003) being slightly high on this camera, ≤ 0.26 px at the frame edge;
  not corrected (one camera, nothing in the metadata predicts it).
  The earlier "≤ 0.3 px" understated it for close focus: at magnification
  0.84 per mille the grid was off by ~2.7 px from left to right edge. On
  real photos the brightest view drifted 1.8–2.2 views between the left and
  right edges of close-focus shots; now 0.25–0.4. `DECODE_VERSION` 5 rebuilds
  cached light fields; HDR grid sidecars from before are refined afresh.
- Not checked: other cameras' metadata offsets (only one camera in the library).
- HDR thumbnails are now rotated like the editor shows them (they were sideways
  for photos held in portrait).

**Factory calibration files (2026-12-07), from the backup's `C:\T1CALIB` /
`C:\T2CALIB`:**
- `MOD_0002.RAW` is a white image (12-bit packed like a photo, mean ~880, channels
  nearly equal). Folded like a photo it puts the lenslet centres at **dy +2.71,
  dx −0.10 px** from the metadata origin, an independent check of the fold result
  (+2.67 / −0.14 from photos).
- `T1CALIB\MLACALIBRATION.TXT` has the factory grid per zoom/focus position (disc
  origin, step vectors, rotation, scale). x step is 9.9996–10.008 px depending on
  focus; the pupil magnification above reproduces it from the photo's own
  metadata, so no lookup is needed. (Its y step is ~0.2 % larger than hex ×
  scale and doesn't match the photos; its convention is unclear.)
- **Flat-fielding with the white image does NOT work** for these photos: its lenslet
  discs fall off much faster than the photos' (it is the one for zoom 100, focus
  1224; the camera has 62), so dividing by it made the outer views
  ~2.2× brighter than the centre view instead of ~0.7×, doubled the colour spread
  between views and washed out refocused images. Not used. White images for the right
  zoom and focus were tested later and lost too (see "Flat field" below).
- `T2CALIB\HOTPIXEL.RAW` is a dark frame (mean 216, ~15,000 pixels above 1000). Not
  used yet: at the ISOs in the library, sensor noise dominates.

**Fixed: magenta highlights (2026-12-07).** Pixels clipped on the sensor (raw 4095,
which every library photo reaches) came out pink: white balance turns (1, 1, 1)
into the WB gains and the colour matrix amplifies that. `color.neutralize_clipped`
now blends pixels above 90% of saturation toward neutral (in white-balanced terms)
right after demosaic, before the views are sliced, so refocused images don't
mix pink and true-colour views. Measured on 4 library photos with blown lamps and
skies: the pink excess in near-white areas went from +0.06–0.13 to 0.00–0.02,
the rest of the image is unchanged. `DECODE_VERSION = 3` (caches rebuild once).
Not applied to HDR merges, whose highlights are real values above 1.

**Battery guard for keep-awake (2026-12-07).** The camera was found at 0% and
switched off the morning after a night connected over USB with Studio holding its
idle power-off paused (the battery was only read on connect, so nothing noticed).
Whether this PC's USB port charges the awake camera is not yet measured. Studio now:
- reads the battery every 2 minutes while connected;
- below 15% and not charging, turns the camera's idle power-off back on (once) and
  says so; at connect it doesn't pause idle power-off if the battery is already low;
- shows "on USB but draining" when Vbus is present but the current is negative.
Tested offline (fake camera + offscreen Camera tab); not yet seen on the camera.
**Measured 2026-12-07:** awake on this PC's USB at 100%, `rfibat` read six times
over 2 minutes showed +0.13 → +0.11 A (charging, tapering), 4.20 V, 29 → 31 °C.
So this port does charge the awake camera; the guard matters for weaker ports
and hubs.
**Battery number fixed (2027-01-01).** `rfibat` prints two charges and Studio used the
gauge chip's. The camera's screen shows a scaled one that reaches 0% with about 24% left by the
gauge, so the 15% guard only acted once the camera was past its own 0%. The label, the
guard and the time-lapse stop now use the screen's number. This may be part of why the camera
was found flat; not proven.

Planned features, in order:
1. ~~Manual exposure / ISO / EV controls next to "Take a picture" in the Camera tab.~~ Done (above).
2. ~~Exposure bracketing~~ and ~~merge into a refocusable HDR light field~~ (done, above).
3. ~~Focus bracketing (`rfitamron af <pos>`) to extend the refocus range.~~
   **Shooting done 2026-12-07, verified on the camera** (Camera tab → Lens →
   Bracket 3/5/7 shots → "Take a focus bracket"; `capture.focus_bracket`). One
   viewfinder session; focus steps evenly from the zoom's infinity focus to its
   nearest calibrated focus (`capture.focus_positions`); exposure as in an
   exposure bracket (Manual: as set; Auto: the first frame meters, the rest are
   manual at that exposure); focus and exposure put back afterwards, also on
   error. Imports are tagged `item.json` → `focus_bracket: {id, index, count,
   focus, zoom, exposure}`; the Library shows "Focus 2/3 · step 620". Hardware
   run at wide (982): asked 595/620/645, recorded 590/615/640, infinity lambda
   4.4/12.2/20.1, all 1/60 s ISO 794; the sharp plane moved from refocus slope
   −0.4 to −1.0 to past −1.5. The camera had started a new folder (103PHOTO)
   and the newest-folder listing found the frames.
   **Merge done 2026-12-07, verified on hardware brackets** (`studio/focusmerge.py`;
   Library → right-click any frame → "Merge focus bracket"). The frames are not
   merged pixel by pixel (each focus is a differently sheared light field): the
   new item keeps a copy of every frame (`<stem>.RAW` = farthest focus,
   `<stem>_F<i>.RAW`) plus `<stem>.FOCUS.json`, and puts them on one refocus
   axis, global slope = local slope + offset_i. A render uses the frame whose
   local slope is nearest 0, cross-fading over the middle 30 % between two.
   Click-to-focus takes the sharpest frame; auto-focus, focal stacks,
   all-in-focus, depth, sweep exports and the editor slider use the combined
   range (`LightField.slope_range`). AI upscaling and `.lfp` export are off for
   merges.
   - **Alignment:** centre views registered (scale about the centre + phase-
     correlation shift). Breathing measured: wide 0.1–0.55 %, ~4× zoom 1.25–1.85 %
     (so the scale search is ±3 %). Below correlation 0.5 (a blank wall gave 0.11)
     no warp is applied.
   - **Offsets:** per-pixel depth-from-focus with an exact Fourier refocus (the
     interactive bilinear renderer makes integer slopes look sharpest, which
     pulled the first estimates to 0); mode of the adjacent frames' difference,
     leaving out pixels sharp near 0 in both (fixed sensor/lenslet pattern). A
     measurement needs 5 % of the frame; otherwise the camera's infinity lambda
     is used (0.089 slope per lambda at wide, 0.076 at ~4×; later predictions are
     rescaled by what earlier frames measured), marked "metadata".
   - **Hardware results:** 3 shots at wide: offsets 0.69 / 1.39 (lambda predicted
     0.70 / 1.40). 5 shots at step 880 with a figurine ~30 cm in front of the
     shelf: 0.33 / 0.71 / 1.05 / 1.37, all measured, lambda within 0.05; range
     −1.5…+2.87 instead of ±1.5. On the figurine the merge has **2.8× the fine
     detail** of frame 1 refocused to the same depth (1.9× in all-in-focus; the
     far shelf the same). In the editor: click-to-focus lands on the figurine,
     all-in-focus has figurine and shelf sharp. 3 shots at ~4× on a bookshelf:
     frame 2 measured 1.67 (lambda 1.97); frame 3 was focused nearer than
     anything in the scene, so its offset is metadata (3.96), unverified.
   - **Over Wi-Fi + a very near object (2026-12-07).** First try: frames 2-4
     were all shot at focus 683 instead of 718/731/744. In the viewfinder the
     camera moves focus back by itself ~1 s after `rfitamron af` (seen: 752 ->
     675 within 1.2 s), and each Wi-Fi frame first re-read six exposure
     settings (~2.5 s). Fixed: the exposure goes in before the focus move and
     the press follows it directly; afterwards each frame's recorded
     `focusStep` is read from its .TXT, stored as `recorded_focus`, and a
     frame more than 6 steps off is reported. Retest at 1x (zoom 957): asked
     618/630/643/656/668, recorded 613/625/638/651/663 (a steady 5 below; all
     distinct). Merge: all four offsets measured, range -1.82..+2.59 (4.4).
     The near frog's body sharpens only at the top of that range (+1.7..+2.6)
     and its nearest part stays soft everywhere: it is nearer than the
     calibrated near focus the bracket stops at, so extending the bracket
     past `focus_range` (the camera's own focus went to 821 at that zoom,
     range 618..668) is the next step for macro subjects. All-in-focus leaves
     halos at the frog's edge. Scene reference for later depth checks: the
     back wall is ~4.07 m (13.35 ft) from the camera.
     **Macro focus brackets** (Lens → Bracket → "Macro"): `lens.macro_focus`
     goes past the calibrated near focus by 1.5x the calibrated span (max 100
     steps, never past the table's largest step). Probe at 1x with the amiibo
     frog touching the lens: single shots at 663 / 739 / 816 -> soft / sharp /
     past it; the camera itself had focused at 821. Macro bracket over USB at
     1x: 618..743, recorded 613..738, merge range -4.96..+1.5 (6.5 vs 3.0 for
     one photo): the frog's print and the base edge sharp at -0.65..+0.42,
     printer and plant at -3.9..-2.8. All-in-focus gets all of it but shows
     pink blotches on the plain wall and halos at edges (depth pick wanders on
     textureless areas). **Fixed (2026-12-07):** `engine.fuse_focal_stack`
     measures sharpness on a lightly blurred image above each slice's noise
     floor, refines the peak between slices, trusts a pick only where the peak
     stands 2..8x the noise above the stack's median, fills the rest from
     confident neighbours (coarse to fine), smooths the index and blends the
     two nearest slices. On the macro and Wi-Fi merges the wall blotches and
     edge halos are gone with the frog print, plant and printer as sharp;
     single photos look the same apart from cleaner flat areas. `dff`
     confidence is now 1 + that trust (depth_map uses it the same way). Focus is put back clamped (728, not
     the camera's own 821); the camera re-sets it in the viewfinder anyway.
     **Fixed: click-to-focus said 0.00 everywhere on the macro shots
     (2026-12-07).** Bilinear resampling blurs a view by f(1-f) of its
     fractional shift, so slopes that shift the views by whole or half pixels
     (0 above all) kept them sharper than any slope between: focus_at and
     autofocus snapped to multiples of 0.5. They now measure on renders where
     every view gets the same total smoothing (`engine.shift_even`, a 3-tap
     top-up to variance 0.25), plus a little more blur against noise. On
     synthetic planes they land within 0.06 of the true slope (was 0 / 0.5 /
     1.0); on the macro shots points now differ (frog +0.2..+0.7, printer
     -0.45..-1.5) and autofocus moved off 0. Display renders are unchanged.
     The all-in-focus focal stack still uses plain bilinear frames: measured on
     two photos (17 slices), even frames moved the confident depth picks by a
     median 0.036 slope (p90 ~0.1, a fifth of a slice) with no clear loss of
     clustering, for twice the render time (2.5 -> 5.4 s). Not worth it.
     **Wi-Fi transfers dropped twice** right after shooting: a 1 MB read timed
     out, the client fell back to 64 KB reads, then the camera closed the
     connection (with the idle timeout paused too); reconnecting and
     importing again worked both times. **Handled (2026-12-07):** a dropped
     Wi-Fi download now reconnects (unlocking again) and starts that file
     over, once (`LytroClient.download_file` / `_reconnect`; reads change
     nothing on the camera). Tested against the fake camera dropping the
     link mid-file. **Verified on the camera 2026-12-07** (Wi-Fi): a 16 MB RAW
     with the PC's socket cut 4 s in reconnected, unlocked again and
     restarted; the copy was byte-identical to a clean download (16.6 s
     against 10.0 s). That was a drop from the PC's side; the camera's own
     drop after shooting hasn't recurred since. Its cause is still unknown.
   - **Faster opening (2026-12-07):** every open used to despeckle and rectify
     each frame's views (~7 s per frame; a 5-frame merge took ~90 s in the
     editor). Now the decode cache stores the views already despeckled
     (`lightfield.npz` → `despeckled`; older caches are converted once on their
     next open, keeping their date) and the rectified views go in
     `cache/views.npz` (float16, ~31 MB; `VIEWS_VERSION`). A merge copies both
     from its frames; the alignment warp is one vectorised pass. Measured:
     single photo 7.3 s → 0.2 s, 3-frame merge 28 s → 1.8 s, 5-frame merge
     ~42 s → 3–4 s (editor open with auto-focus under 10 s); first HQ render
     2–4 s. Renders match the previous code to float16 precision (max 0.0005).
   - The editor's focus slider label was backwards; it now reads "far ↔ near".
4. ~~Remote zoom slider~~ **Done 2026-12-07, verified on the camera over USB**
   (`extralytro/lens.py`; Camera tab → Lens: Zoom wide↔tele, Focus far↔near).
   `rfitamron az|af <step>` moves the motors (929→860 in < 1.5 s; full 982→100
   fine) but only in the viewfinder: on the USB screen the lens driver is
   unpowered, so moves are wrapped in `rfiusb 0`/`rfiusb 1` like a capture.
   Lower zoom steps are tele (100 ≈ 8×), 982 is wide. **Zoom alone blurs the
   shot**: the camera keeps focus on an infinity curve tied to zoom, which is the
   first focus entry per zoom in the factory `C:\T1CALIB\MLACALIBRATION.TXT`
   (860→706, 982→595; matches the library's photos with infinity lambda ~5).
   Zoom 860 with focus left at 608: infinity lambda −21, blurred at every
   refocus; with focus 706: 4.5, sharp. So zoom moves focus to the interpolated
   infinity focus; the Focus slider then spans the calibrated focus positions at
   that zoom. Studio fetches the calibration file once per camera (21 KB) into
   `<library>/_calibration/<serial>/`. At 8× the refocus range is narrow: a
   shelf ~2 m away was sharp at focus 830 (far) and blurred at 1034. The capture
   itself nudges focus by ~5–20 steps (706→701, 830→848), as it always does.
   **USB reset seen once**: during a Studio focus move the camera re-enumerated
   on USB (Windows errno 55, new LastArrivalDate) and the handle died; 5 scripted
   moves and ~20 viewfinder round-trips didn't reproduce it. The USB client now
   reopens and unlocks the camera on errno 55/1167/6 and raises `DeviceReset`;
   lens moves (absolute, so harmless to repeat) run once more, nothing else is
   repeated. **Verified over Wi-Fi too (2026-12-07):** `lens.set_zoom` 957 → 860
   in 1.7 s (focus to 706, the infinity focus there) and back in 1.8 s; the
   lens is powered in the Wi-Fi viewfinder, so no screen switch is needed.
   Putting focus back with `set_focus` landed on 728 for a start of 729.
5. ~~Time-lapse: interval capture plus auto-import, driven from Studio.~~ Built
   and **run on the camera 2026-12-07** over USB. Camera tab → Time-lapse: every
   30 s–1 h, N frames or until stopped. Each frame is an ordinary tethered shot
   (the verified `capture()` path, with the Exposure box's settings; bracketing
   must be off) plus an import when "Import new photos" (was "Import after shooting") is on; imports are
   tagged `item.json` → `timelapse: {id, index, interval, count}` and the Library
   shows "Time-lapse 3/30". Schedule: frame k at start + k × interval; a frame that
   overruns is followed by one immediate frame, never a burst. Stops by itself
   when the battery is under 15% and not charging, when free space is under
   200 MB, or after 3 failed frames in a row; other camera buttons are disabled
   while it runs. `studio/timelapse.py` (scheduler, no Qt) has 7 tests; the
   controller was run offscreen against stubbed camera jobs (3-frame run, stop
   button, low-battery stop). **Hardware:** a first 5 × 15 s run worked (all 5
   imported and tagged) but frames came every ~30 s. Timed steps of one frame:
   listing the card 6.3 s (done twice: before and after the shot), `capture()`
   11.8 s, download 6 s. Shots now list only the newest DCIM folder (and any
   later one), 1.8 s instead of 6.3 s; this also speeds up "Take a picture" and
   brackets. A frame is ~22 s, so 15 s was dropped and 30 s is the shortest
   interval; a 3 × 30 s rerun imported frames exactly 30 s apart. The camera
   stayed awake throughout and **charges while awake on USB** (`rfibat`:
   +0.30 A, Vbus 1, 93→94%; gauge capacity 1.775 of 1.916 Ah design, so the
   battery itself looks healthy). The earlier drain to 0% is still unexplained
   (possibly a different port, or the PC sleeping its USB ports overnight).
   **Video:** Library → right-click any frame → "Make time-lapse video…" (the whole
   run is used; or select 2+ photos). One focus/view and edits for every frame
   (the first frame's, as the editor opens it), exposure deflickered (mean of
   log auto-exposure over ±2 frames), streamed to MP4 at 1× + Lanczos 2×. Checked
   on 6 library photos (654×654, ~14 s/frame on a first decode, faster cached).
   Batch export now uses the same view/edits helper, so photos never opened in
   the editor are auto-rotated there too.
6. Dark frames (`rfidarkframe`) subtracted to clean low-light/high-ISO shots.
   For context, the user's newest photo was ISO 3200 at 1/35 s.
   **Hot pixels done 2026-12-07** from the factory dark frame instead
   (`extralytro/hotpixel.py`). `C:\T2CALIB\HOTPIXEL.RAW` (ISO 793, 1/4 s, 43 C)
   has ~15k pixels > 1000 and > 600 above their same-colour neighbours; those
   same pixels stand out in real captures (median +20 levels at ISO 200, +200 at
   ISO 3200; correlation with the dark frame 0.66 on 101PHOTO_IMG_0024). Looser
   masks (52k, 158k pixels) removed few extra specks, so 15k it is. Decode
   replaces them with the median of their 8 same-colour neighbours (12 ms);
   no dark subtraction, since dark current scales with exposure and temperature.
   Studio fetches the dark frame on the first connect of each camera (16 MB
   download, verified on hardware: map identical to one built from the backup)
   and keeps `<library>/_calibration/<serial>/hotpixels.npy` (60 KB). HDR merges
   repair their frames too. `DECODE_VERSION` 4; a cache also records the map
   size, so photos decoded before the map existed are redone. Visible effect:
   isolated coloured/white specks gone from single views of high-ISO shots; the
   random ISO 3200 grain stays. `HOTPIXEL.BIN` (75 KB, starts with a count of
   18824?) is probably the camera's own list; not decoded.
   **Live dark frames done 2026-12-07** (`extralytro/darkframe.py`). Firmware RE:
   `rfidarkframe N` stores N in a RAM-only RfiCapture field; SdiModeStill reads
   it and powers the lens driver off for the exposure, so the mechanical shutter
   stays shut (no lens cap needed), and the .TXT says `darkFrame: true`. The flag
   stays set until `rfidarkframe 0`. Verified on the F01: scene correlation
   0.03 with the lens uncovered, factory hot pixels present, lens position and
   `HOTPIXEL.RAW` (SHA-1) unchanged. Measurements:
   - The black level is not the metadata's 168. Per channel it was 167..172 at
     1/16 s ISO 3200, 162..166 at 1/2 s ISO 400, 125..142 at 2 s ISO 3200, and
     192..207 in the factory frame (1/4 s ISO 793), with a top-to-bottom
     gradient of up to 12 levels. Two identical darks differ by ~6 levels
     overall, so a per-shot dark is good to a few levels.
   - Per-pixel subtraction makes shadows noisier: one frame's random noise
     (26 / 42 at 1/16 s / 2 s) exceeds the fixed pattern it removes (17 / 36).
     So decode subtracts a smoothed per-channel level map (128-px block
     medians, bilinear), which adds no noise, and repairs the dark frame's own
     hot pixels (> 8 robust sigma over neighbours) with the factory ones: about
     1,000-4,000 extra, 85% repeatable between two 2 s darks.
   Studio: Camera tab → Exposure → "Dark frame after each picture" (single
   pictures). After the photo it reads the photo's shutter/ISO from its .TXT
   and shoots the dark frame at that manual exposure; the flag is cleared in a
   `finally` and again on every connect. Import pairs a dark frame with the
   previous IMG number when shutter and ISO match, links it into the photo's
   folder as `<stem>.DARK.RAW/.TXT` and hides its own item (kept, so the
   camera copy still counts as imported for delete). The decode cache records
   whether a dark frame was used. First decode +2.5 s. Verified end to end on
   hardware (auto and manual 1 s ISO 200 pairs).
   **Exposure brackets too** (same checkbox): after the whole bracket, one dark
   frame per frame at that frame's shutter/ISO; each dark records its photo as
   `dark_of: "folder/stem"` (the camera may start a new folder mid-session:
   it did, 103PHOTO → 104PHOTO). The HDR merge (`hdr.load_bayer`) uses each
   frame's dark frame through the same `darkframe.prepare` as decode. Verified
   on a 3-frame ISO 800 bracket (1/16, 1/4, 1 s): black shifts of -2..+5
   levels on the short frames and +7..+15 on the 1 s frame, whose shadows the
   HDR uses. A USB reset hit mid-run once (camera did not reboot: uptime
   continuous); dark frames now stop on an error, clear the flag and keep the
   photos.
   **Focus brackets and time-lapses too (2026-12-07)**, same checkbox. A focus
   bracket gets one dark per frame after the bracket (shutter closed, so focus
   doesn't matter); a time-lapse gets one right after each frame (same sensor
   temperature), returned apart so it isn't counted as a frame. With darks a
   frame needs ~32 s over USB, so 30 s intervals run late (Studio says so).
   The focus merge now copies each frame's dark beside its `_F<i>` copy (only
   frame 0's came along before, so frames 2.. decoded without). Verified over
   USB: 3-frame bracket + 3 darks in 71 s, each paired on import, all three
   merge frames decoded with their own dark; one time-lapse frame + dark,
   decoded with it (black 168-171). Test shots deleted afterwards.
   **ISO above 794 is not real sensor gain:** every photo in the library with
   `.TXT` iso above 794 (auto up to 3200, and a manual ISO 3200 dark) records
   `analogGain` gr 15.875, the same as manual ISO 794. So a dark shot at the
   `.TXT` ISO has the photo's real gain. **Checked on a lit scene
   (2026-12-07):** manual 1/60 s at ISO 400 / 794 / 1600 / 3200 gave raw means
   9.9 / 20.8 / 20.9 / 20.8 above black (same gain 15.875 for the last three).
   So the ISO list now stops at 800, and exposure brackets no longer count on
   ISO above 794 for extra stops (`shooting.ISO_REAL_MAX`; before, a +2 EV
   frame at the slowest shutter claimed stops it didn't get).
   **Master darks (2026-12-07):** Camera tab → Exposure → "Build master
   dark…" shoots N dark frames (default 16) at the manual shutter and ISO,
   downloads each, deletes it from the camera once its RAW and TXT are here at
   the camera's sizes, and averages them into
   `_calibration/<serial>/darks/master_<µs>us_g<gain>.npz` (fixed pattern +
   level, float16, ~20 MB). Decode looks one up by camera, shutter (2%) and
   real sensor gain (`analogGain`), subtracts its per-pixel pattern after the
   level correction, and repairs its hot pixels; with no live dark its level
   is used. The decode cache notices a master being added or removed.
   Measured (16 darks at 1/16 s ISO 794, the exposure auto lands on in low
   light, 12 library photos): per-pixel random noise ~21, fixed pattern ~17.
   On a held-out dark, residual 30.0 → 26.5 with a master of 8 (2: 30.5,
   worse; 4: 27.9). On 5 real library photos at that exposure, shadow noise in
   the raw went 32.8 → 27.7 (~15%), stable across days; after demosaic and
   develop the centre view's shadows only improved ~3%, hard to see. So: a
   small, free gain once built, not a big one. Masters made: 1/16 s (16
   frames) and 1/60 s (8 frames, built by the Studio job over USB in 201 s,
   through a USB reset) at gain 15.875; together they cover 24 library
   photos.

Nice to have:
- ~~A read-only settings browser.~~ **Done 2026-12-07**: Camera tab →
  "Camera settings…" (`extralytro/settingsdb.py`, `studio/settings_dialog.py`).
  It sends only `rfisettings` and downloads `B:\SETTINGS.TXT`, `USER.TXT` and
  `STATE.TXT`; each live value is shown with the file it is saved in, a meaning
  where known, and notes for anything odd: changed in RAM but not saved yet, in
  a file but not in RAM, in RAM only, or duplicated. Filter, "only entries with
  notes", JSON export; `ShareModePassphrase` and `ManualAuthToken` are masked
  unless "Show secrets" is ticked (also in the export). Verified on the F01: 42
  settings (23 SETTINGS, 11 USER, 7 STATE). The one flag is a stray RAM-only
  duplicate `EnableManualControls: 0` (an int; the real entry is the bool in
  USER.TXT). The files are clean, so it should go at the next reboot.
- ~~A status message on the camera's screen via Lua `rfi.layer.*`.~~ **Not
  possible on stock firmware 1.0a208 (checked 2026-12-07).** The text API
  exists (`rfi.layer.new/size/fill/hline/text2/show/hide/free`, used by the
  firmware's own script menu `menu.lua`), but it is only bound in the GUI Lua
  state that `rfiluagui` starts; `rfilua3` (what Studio uses) has no
  `rfi.layer`. `rfiluagui` asks the current UI mode to run Lua through its
  mode command callback (table slot +0x34, command 0, `RfiUiMode.c`
  0x80076850); on hardware it answered "Current mode does not support Lua" on
  the USB screen and in the viewfinder. Statically, of the ~60 UI mode tables
  passed to the mode switch (0x80076a84), none handles command 0: the only
  real callback is the USB-connected mode's, and it only handles command 1,
  which **enters firmware-update mode** (0x8005954c) — never send that. So
  on-camera text needs custom firmware (a mode that accepts command 0).
  **Refined 2026-12-09 (research repo):** the image has no binding for `rfi.layer` at all
  (no `new`/`text2`/`hline`/`show` names anywhere, while every `___inspect*` name is
  there), so the scripts that call it are leftovers. Custom firmware would have to add the
  drawing functions too, not only a mode. `rfi.inspect` only reads UI state.
- Remote button presses. **Mapped 2026-12-07; no UI yet.** `rfi.input` only
  *reads* buttons (`wait`/`mask`/`unmask`/`clear`), it can't press them. The
  firmware's way in is `rfiinject ["verbose"] <event> [args]`
  (`cmd_rfiinject` @0x80138ea4, RfiConsole.c), which feeds RfiGestures.c:
  - `touch-down` / `touch-up <x> <y>`: the touchscreen. **Verified over USB:**
    an injected tap in the viewfinder made the camera autofocus ("AF-SML
    complete at focus position 703"). The coordinate range isn't known yet
    (accepted 0..65535; 64,64 worked).
  - `slider-down` / `slider-up <x 0..100>`: the zoom slider.
  - `button-down` / `button-up <0|1>`: 0 is the shutter (`rficapture` is
    exactly an injected button-0 press), 1 is power (its press starts the
    long-hold power-off handling).
  - `usb <a> <b>`: a fake cable event.
  `extralytro/safety.py` now checks the event: touch, slider and button 0 pass;
  button 1 (power) is "risky"; `usb` and unknown events are blocked (the
  USB-connected screen's only command enters firmware-update mode).
  Open: what Studio should offer. The obvious one is tap-to-focus by clicking
  the live view (Wi-Fi), once the touch coordinate range is mapped.

**Auto-import from the camera's own shutter (built 2026-12-09, one picture on hardware 2027-01-01).** Over
Wi-Fi, `studio/events.py` listens on the camera's event port (TCP 5677, one
`[Name] detail\r` line per event, heartbeats every 100 ms). After a
`NewPictureAvailable` or `PictureDeleted` event and a 1.5 s quiet period, Studio
lists the card again. Photos that weren't in the last listing, and aren't already
being imported, get imported when "Import new photos" is on. Nothing happens before
the first listing after connecting. If the link drops, the watcher reconnects with
a growing pause (2–30 s); if the port never answers, it says so in the log. USB has
no event port, so nothing changes there. Tests: `tests/test_events.py` (fake event
server, line endings, reconnect, the tab's import decision). **On hardware
(2027-01-01, outside Studio):** 5677 answers while 5678 is open, and each of 5 shutter
presses gave `NewPictureAvailable` with the picture's id 2.4-3.1 s later. **In Studio** one
press brought the photo in by itself. It took 2 minutes, 37 s of them fetching the other 67
thumbnails again; thumbnails are now kept and only new photos' are fetched.
**Closing the event connection makes the camera drop the command connection** within 0.2 s
(3 of 3). That broke Reconnect, and closing Studio left the camera's idle power-off off.
Now the events close before a new connection and after the last command: 3 connections in a
row worked on the camera. If the watcher itself loses its link, the command link may still go
with it; a download then reconnects by itself, other commands need Reconnect.
**Closing Studio during an import** used to freeze it and then crash it. Now the download ends
at its next read (`client.stopping`), and the next connection finishes the photo when "Import
new photos" is on (`Library.unfinished`). On the camera: closed in 1.3 s partway through a RAW,
and the finished RAW was identical to an earlier import.

**0.5.0-alpha.1, the Windows download (2027-01-01):** the maintainer tried it with the camera over USB
before it was published and found no problems. The steps weren't written down, so closing during an
import over USB is still to check. The Wi-Fi fixes above were tried from source, not in the download.

**0.6.1-alpha.1, the Windows download (2027-01-02):** the maintainer tried it before it was published and found no
problems. The splash screen worked and the window loaded as normal. The other steps weren't written down, so the other open
points listed with each change above still stand.

**Sending scripts to the camera (2027-01-01).** Over Wi-Fi Studio now uses the fast upload
(`camfiles.put_file_native`): a 5.5 KB script took 0.9 s on the camera and read back identical.
The Lua-console upload is the fallback, and the only way over USB. In the one try over Wi-Fi
that day it failed: the file was opened, but the camera's answer never turned up in the
console text. Probably lost among the camera's log lines; not looked into. The on-camera
scripts themselves still haven't been run from Studio.

## Later

**Direction (the user, 2027-01-01):** what Lytro Desktop 5 could do, Studio should do too, or better, and by
itself where it can. Methods are our own.

**Automatic first, full control for those who want it:** a photo should look good untouched, but every
automatic choice can be seen, changed, switched off and put back to automatic, one by one. The
everyday controls stay few; the rest sits in an "Advanced" part that is closed at first. Changes never touch the
original, and a user's own settings can be saved as a preset.

**Reality before look-alike:** Lytro Desktop 5's pictures are the benchmark, but where they and reality disagree, follow reality. So judge changes on known
truths first (white squares, hidden sensor pixels, simulated dim photos), then on Lytro's pictures. Contrast,
colour strength and sharpness were partly fitted to Lytro's pictures and still need such a check.
Painted blur stays out: it makes up what the camera didn't record.

Features the user wants eventually, not now:

- **Persistent Wi-Fi:** have the camera auto-join a home network through its
  settings DB, so Studio and the phone app can reach it without switching
  networks. It writes settings, so it needs its own safety review first.
- **More comfortable 3D pictures:** the stereo pair and anaglyph put whatever is in focus
  level with the screen, so nearer things cut off by the frame stick out awkwardly. Work
  out the nearest thing along the picture's edge and put that level with the screen
  instead. Only the two views' sideways offset changes; they stay real views.
- **Focus animations that follow the subjects:** the focus sweep runs over the whole range,
  also where nothing is in focus. Find the distances where the photo has something sharp and
  move between those, resting on each. Real refocusing only, no painted blur.
- **Flag flat photos:** a "not much depth" label in the Library for photos where refocusing
  and 3D will do little, from how far the focus map spreads (ignoring blank areas).
- **Shadows, Highlights and Contrast that keep colours** (`apply_edits_display` in `studio/engine.py`;
  do this one first): Shadows adds the same amount to red, green and blue, which washes colour out: at
  +100 a dark red's saturation goes from 0.76 to 0.34. Contrast does the opposite: at +40 a red goes from
  0.57 to 0.72 (2027-01-01, worked out on single colours). Change the brightness and scale the three
  colours together instead. Highlights also runs after bright parts are cut off at white, so it darkens them
  without bringing detail back; it should run before that. Photos with saved adjustments will look
  different, so old ones need to keep their look, as with `from_saved`.
- **Tilted focus:** let the sharp distance change across the picture, so a whole tabletop or a receding
  wall is sharp. Real refocusing with a different focus per spot, no painted blur. Automatic: click a surface
  and fit the tilt to its distances in the focus map.
- **Focus spread:** keep a range of distances sharp, such as a whole face or flower, and leave the rest with
  its real blur. Automatic: click a subject and take the range from its own depth.
- **Crop and straighten:** the Edit tab only has rotate by 90 degrees and flip. Automatic: the camera records
  which way was down. In 84 of 86 library photos that reading is usable, and 61 of those were more than 1 degree
  off level (typical: 1.9). Not checked yet against real horizons; offer it as a button, as some tilts are meant.
- **Blacks, Whites and a slider per colour:** Blacks and Whites set by themselves from the photo, without
  cutting anything off; the colours (red, yellow, green, cyan, blue, magenta) start at 0.
- **Black and white, and toning:** now only an on/off box. Black and white: how bright each colour becomes
  (a red-filter look darkens a blue sky), plus its own contrast. Toning: sepia, cyanotype, warm, cool or any
  colour, with a strength, and separate colours for shadows and highlights. Automatic: a starting mix that
  keeps things apart that differ only in colour. Ready-made looks are just starting points for the sliders.
- **Filters that use distance** (the user wants all of Lytro Desktop's filters matched, in our own way: own
  names, own methods, own look). One click gives a good result for this photo, with the subject found from the
  focus map; then a strength, where it starts, and each part of the effect can be changed. They are effects,
  so they are never on by themselves and come off again without a trace. Working names:
  - *Colour subject:* colour fades to grey away from the subject.
  - *Stand out:* the subject gets a little more light, contrast and colour, the rest a little less.
  - *Soft background:* the widest blur the lens really recorded, with the whole subject kept sharp (needs
    "Focus spread"). No painted blur, so it can't go past the real lens.
  - *Noir:* strong black and white with darker corners, on top of "Black and white, and toning".
  - *Old film:* faded tones, a colour cast and grain.
  - *Tiles:* small tiles on the subject, large ones far from it.
  - *Rippled glass:* the background seen through uneven glass, the subject clear.
  - *Funhouse mirror:* the picture stretches and squeezes with distance.
  - *Line drawing:* outlines from the photo and from jumps in distance, so objects get cleaner lines than
    the photo alone gives.

  Start with the first five: they need only the adjustments above. Flat photos have little distance to work
  with, so say so there (see "Flag flat photos").
- **Manual control of what is automatic now:** white balance by clicking something grey or by colour
  temperature; separate strength and size for sharpening, and for brightness and colour noise; a tone curve
  with a histogram that shows cut-off shadows and highlights; lens fringe and corner brightness correction;
  and how much the learned clean-up steps do, including none.
- **Adjust by distance:** brightness, contrast, colour or black and white for only the background or only the
  subject, with soft edges. Automatic: find the subject from the focus map. Only changes what was recorded.
- **Copy adjustments to other photos, and undo:** neither is in the Edit tab. Automatic white balance and exposure
  should still be worked out per photo.
- **Edit in another program:** export a 16-bit TIFF, open it there, and show the saved result next to the
  original in the Library.
- **Load an edited depth map:** depth maps can be exported but not brought back, so a wrong spot can't be fixed.
- **Animations that combine moves:** focus, zoom and viewpoint in one, made from what the photo holds, and a
  simple one for flat photos. Builds on "Focus animations that follow the subjects".
- **Pictures for lenticular prints:** a numbered row of evenly spaced sideways views. Small: `wiggle_frames`
  already makes such views.
- **Lens flare, test first:** see how many photos have it. Only if enough do, work out our own way to find and
  remove it, and show it's gone without harming real lights.

## From the research roadmap

The research roadmap's "Do now" and research items, and where they stand in Studio:

| Research item | In Studio |
|---|---|
| 1. `rfiidle 0` on connect | **Done** (680dfb3), verified |
| 2. Phone app | **Started** in its own repo, ExtraCompanion (Flutter, Android first, commit 171baf5). Not yet tested on the camera. |
| 3. On-camera automation: time-lapse, HDR and focus bracketing, motion trigger, dark frames | Mostly the manual-shooting plan above. Studio drives them from the PC; the phone app can launch the same scripts from `I:\lua\`. **Motion-triggered capture: done** (from Studio's live view, Wi-Fi). **On-camera scripts (2026-12-09):** Camera tab → "On-camera scripts" sends a packed, linted Lua tool (time-lapse, focus bracket at Studio's focus spacing, dark frames, a read-only check) to `I:\LUA\` and starts it with `rfilua2`; it keeps running after disconnecting. Tools and packer are shared with the research repo (`extralytro/lua`, `extralytro/luatools.py`). Sending over Wi-Fi verified 2027-01-01; not yet run on hardware. |
| 4. On-camera HUD: focus peaking, histogram, custom menu (`rfi.layer`, `rfi.inspect`, `rfi.input`) | **Not possible on stock firmware**: 1.0a208 has no `rfi.layer` (see "Nice to have" above). |
| 5. Faster transfer | **Done**: 1 MB reads, 3x faster (see Status) |
| 6. Persistent Wi-Fi: auto-join a home network via the settings DB | **Later** (see "Later" above). |
| 7. Map the settings DB | **Read-only browser done** (see Nice to have); meanings are filled in for all 42 keys on the F01 |
| 8. Dark-frame / flat-field pipeline into decode and SR | **Dark frames done** for single pictures and exposure brackets / HDR (item 6 above): smoothed black level + live hot pixels in decode. **Flat-field: tested with matching white images and not used**, because our own estimate is better (see "Flat field" below). |
| 9. RE the `rfi.*` C bindings | Research only |
| 10–12. Custom firmware | Not for Studio |

The research repo's backup is complete (2026-12-06), and Studio's "Back up
everything" now does the same, including the system files (see Status).

### Flat field (2026-12-07)

The only white image we knew of then was `C:\T1CALIB\MOD_0002.RAW` (in the backup
under `system/C/T1CALIB/`); dividing by it already failed (see "Factory
calibration files" above). Decoded like a photo, its views fall off far more
steeply than real photos': two views left of centre it is 0.61 of the centre
view, against 0.78–0.84 in every library photo (zoom 697–982, 8 photos
checked); the corner view is 0.16 against 0.35–0.44. Its centre view also
varies 0.61–1.10 across the frame. Most likely `0002` is entry 2 of
`MLACALIBRATION.TXT`'s zoom/focus table, i.e. **zoom 100 (tele, about 8×), focus 1224**,
where the exit pupil is much closer (43.9 mm against effectively infinite at
the first focus). So dividing wide shots by it would over-brighten their outer
views; it hasn't been wired into decode.

**Result (2027-01-01): tested with matching white images, not used.** Lytro Desktop
keeps the camera's full factory set on the PC: 62 white images, covering 31
zoom/focus positions at 1/100 s and 1/200 s each. We compared them with the falloff
that `extralytro/direct.py` measures from each photo. In 14 photos (10 of them dim),
8% of the sensor pixels were hidden and then predicted from the rest:

| Falloff from | Error compared with our estimate |
|---|---|
| White images nearest in zoom and focus (1/100 s) | Worse on 13 of 14 photos, by 0.05% to 91% |
| 1/100 s and 1/200 s blended to fit each photo | Worse on the same 13, by 0.05% to 29% |

The 14th photo (zoom 100) showed no real difference.

- **Why they lose:** the falloff changes with shutter speed. The lens centre is about
  1.20 times the lens average at 1/60 to 1/100 s, and 1.31 times at 1/239 s. At the same
  zoom and shutter speed, the white images are also brighter at the lens rim than real
  photos.
- **In finished pictures** the typical difference is only 0.1 to 0.5% (3 photos checked),
  but one lost real carpet texture with the white images.
- **Not tested:** the effect on depth maps and side views. The test scripts are not in
  the repo.

### Raw eMMC image (2026-12-07)

USB opens up a research gate too: OPEN_FIRMWARE.md lists a **raw eMMC image**
as still missing, because it needs "a USB transport". The transport works.
The firmware's own debug table @0x807fab20 has generic sector reads, all
`<sector number> [num of sectors]`: `sdread`, `nandread`, `nandreadp`,
`ataread`, `cfread`, `msread`, `ssfdcread` and others (Zcam/Zmisc/Monitor/Fs.c).
`cmd_sdread` (0x80815a38) parses `%li %li %li`; the third number picks the
media (0 → id 5, 1 → id 0x14, 2 → id 0xc) and all of them go to one reader
(0x808155a4) that allocates from the "FLASH" pool. Which id is the 8 GB eMMC,
and whether the sectors come back as a console hex dump, isn't known.
**Emulator trace (2026-12-07, Unicorn with the stock image, `sscanf` and two
allocators stubbed):** `sdread 0 1` allocates a 4 KB buffer and a 0x1230-byte
handle, then calls `FsMediaOpen(handle, "FLASH", …)`, which takes the
filesystem's ThreadX mutex before touching the media driver; the emulator
stops there (no RTOS). So it goes through the normal filesystem media layer,
not straight to the controller. Its only own strings are "FsMediaOpen failed
( 0x%x )", "FsMediaRead failed ( 0x%x )" and "FAILURE !!!"; the dump format
needs the camera. All three selectors (0, 1, 2) take the same path as far as
the emulator gets (up to the mutex, before the media id is used).
**Sent to the camera 2026-12-07 over USB: `sdread 0 1` printed nothing.** No
sector dump, no "FsMediaOpen failed", nothing in the console afterwards
either. The camera was fine afterwards (battery, `dir I:\DCIM`, console all
normal).

**Where the output goes (2026-12-07): not the explanation.** The sector bytes
print through the dump helper 0x807e9f7c with `fprintf` on newlib's
`stdout`, while the errors use `LogPrintf`. The guess was that `stdout`
doesn't reach Studio. **Disproved on the camera:** `dump c 2147487744 16`
(same helper, same `stdout`) came back over USB at once (`0x00001000: 00 00
… ................` and the prompt; the bytes match the image). So both
print paths reach the console.

Every way out of the reader prints: open failure → "FsMediaOpen failed",
read failure → "FsMediaRead failed" + "FAILURE !!!", success → the hex dump;
the flagged second path (byte 0x808143e4 == 1, reads all sectors in one call)
is the same. The only silent exit is a sector count of 0, and the count was 1.
And `sdread` never printed its prompt: the USB shell got only the echoed
line break and then nothing for 3 s (`ver` prints only a line break and
`\DCIM>` over USB,
so the console itself was normal afterwards). So `sdread 0 1` hadn't finished ~8 s
after it was sent.

**`txt` (2026-12-07, after the `sdread`): nothing is stuck.** The ThreadX
table shows 73 threads and none waiting on a mutex or semaphore; USB
commands run on `RfiUsbMonitor`, which was ready (it was running `txt`). So
`sdread` did finish later. Its output was most likely thrown away:
`LytroUSBClient.unlock()` drops whatever is buffered on the console (meant
for the boot log), and the next check for late output ran right after an
unlock. Best reading: the SD driver's open or read on port 0 took a long time
(card-init timeouts on an empty or idle port would do it), then printed an
error or the dump after nobody was listening. To find out, send it again with
one connection kept open and the console polled for a minute or two, without
unlocking in between.

**Resent 2026-12-07 on one connection, polled: it stalls the flash
controller. `sdread` and the other raw media commands are now BLOCKED in
`safety.py`.** Within seconds the camera's USB link reset (Studio: "the
camera's USB connection reset"). Read back without discarding the buffer,
the console showed `Mass Storage CBW read - failed`, then `FCU failed: timed
out!` / `FCU failed while waiting for End of Transfer` (V8 Addr 0xFA, Start
Sector 13624373, 1 sector), then the USB mode bouncing to the viewfinder and
back (`USB callback returned in 5128ms [1 -> 5]`). FCU is the flash
controller unit: port 0 is the live eMMC's controller, and the raw read
fought the filesystem and USB mass storage for it. **No reboot** (uptime kept
counting, ~8,860 s), and afterwards the filesystem read back normally: 37
captures, `B:\SETTINGS.TXT` / `USER.TXT` / `STATE.TXT`, free space unchanged
(5,951,651,840 bytes). Blocked now: `sdread`, `cfread`, `ideread`, `ataread`,
`msread(p)`, `ssfdcread(p)`, `nandread(p)`, `nandnsread(p)`, `noraread`,
`noriread`, `norreadp`, `mdirect`, `mspeedtest`, `set_media`/`smed`, `mount`,
`mountx`, `mountdram`, `burstmode`, `mretry` and the `*extra` file writers.
**Raw eMMC image: only by a RAM module that reads through the filesystem's
own locked media calls, or with an external reader.** Not through the
monitor.

`I:\CRASH005.LOG` (new since the 2026-12-06 backup) is **not** from this:
it is from an earlier power-on (uptime 124 s, over Wi-Fi, battery 90 %
discharging), "Allocator - pool not found" in `RfiUsbMonitor`, right after a
raw memory read (`0x803BE334 = 0xAFBF009C`): the RAM-loader test noted under
Status, already in Studio's backup.

What the media ids are: `0x803f19cc` maps id → driver open stub. **Id 5 is
the SD/MMC driver (`Os/Fs/Media/Sd/Fx_sd.c`, FUN_80399998 with port 0), id
20 the same driver with port 1, id 12 another driver (0x8039ac8c), id 0 "no
media".** The SD open first sets a hardware clock (`Os/Cgu/Cgu.c`). The eMMC
is on one of the SD ports. Opening the port the filesystem already uses may
re-initialise the card under the mounted volumes; port 0 being slow hints
that `sdread … 1` (port 1) is the eMMC, so it stays untried (selector 1 → id 20 is port 1;
selector 2 → id 12). When it finishes, the reader closes the media (FUN_80388838, `fx_mc.c`)
and frees both buffers. Even with its output
visible, 8 GB as hex text would be days of transfer: the realistic goal for
`sdread` is the boot area and partition table, and a RAM module writing
sectors to a file is the route to a full image.

## Platforms and license

- **Linux and macOS: from source, added 2026-12-07, not yet tried with a camera on either.**
  `setup.sh` / `run.sh`; the library's "Show in folder" uses
  `QDesktopServices.openUrl`; `tools/linux/60-extralytro.rules` (udev, VID 24cf
  PID 00a1, `uaccess`) for USB without root; macOS refuses USB with a "use
  Wi-Fi" message, since the OS claims the camera as a disk; the installer skips
  AI on Intel Macs (torch has no Intel-Mac build). CI now runs the tests
  on Windows and Ubuntu (`tests.yml`) and on macOS daily (`tests-macos.yml`).
- **Packaged builds, added 2026-12-07.** `packaging/extrastudio.spec`
  (PyInstaller) and `.github/workflows/build.yml` (all three OSes, by hand or on
  a `v*` tag; uploads a zip/tarball per OS). Core app only: torch is left out,
  and the app adds it on request (see "AI in the packaged app" above). Built and
  started on this PC (266 MB, starts and quits cleanly with `EXTRASTUDIO_SMOKE=1`).
  Never bundle the Depth Anything Base/Large weights (CC-BY-NC).
- **License: GPL-3.0-or-later**, applied 2026-12-07 (`LICENSE`). All dependencies are
  compatible: PySide6 is LGPL, torch BSD, transformers and Swin2SR Apache.
  Keep `firmware/` from the research repo private.

## Never use from Studio

These risk the hardware or the connection:
- `rfilenslambda`, `rfilensconv` (overwrite lens calibration)
- `rficharger w`, `rfimcu*`, `rfibat w*`, `rfibatwritedfi`
- `rfifsck`, `rfiwifimode off` (drops the link)
- general `rfisetsetting` / `rfisetsettingex` writes, except for keys understood from a
  probe, and `rfiresetsetting`

`extralytro/safety.py` blocks these (since 2026-12-26) as well as the brick and erase
commands. All six `rfimcu*` commands are blocked. `rfibat` is
allowed only without arguments, `rfiwifimode` only alone or with `share` / `sync`, and
settings writes only for the manual exposure and ND filter keys `shooting.py` uses, each
with its verified setter. The check sees the command line only: inline Lua (`rfilua3`)
that calls `rfi.monitor` isn't scanned, though the packed on-camera tools are linted
against their own short list.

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
- **Battery:** `rfibat` prints `Battery at V volts (N%)` (the screen's number),
  `State of Charge: N%` (the gauge chip's, higher), `Voltage: V`, and `Vbus: d;`
  for USB power.
- **Clock:** `rfigettimestamp` gives `timestamp = <Unix s, UTC>`, and
  `rfisettimestamp <s>` sets it. The clock resets to 2011-01-01 when power is lost.
- **Idle:** `rfiidle 0/1` pauses or restores idle power-off (RAM only).

## Environment

- **Environment:** `.venv` is Python 3.12. Run `setup.bat` again to move an older one from
  torch 2.4.1 + torch-directml to the current torch.
- **Setup:** `setup.bat` picks CUDA / ROCm / XPU / MPS / CPU per machine.
- **Old venv:** `.venv-old-cpu` can be deleted.
- **AI weights:** Swin2SR 4x and Depth Anything v2 Small, in `~/.cache/huggingface`. Nothing uses
  `~/.extralytro/models` any more (it held DistgSSR, removed in 0.5.0-alpha.1).
- **Research repo:** ExtraLytro stays the research repo. The `extralytro/`
  package here was copied from it and has since diverged (usb, formats, camops,
  device, the listing fixes). Port fixes deliberately.
