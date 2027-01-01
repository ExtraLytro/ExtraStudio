"""Camera-management operations shared by scripts and ExtraLytro Studio.

Works with either LytroClient (Wi-Fi) or LytroUSBClient (USB): only the public
client API (shell, download_file, battery, info) is used.

    folders(cam)                  -> ['100PHOTO', ...]
    list_captures(cam)            -> [Capture(folder, stem, files={ext: size})]
    pull(cam, cap, dst_dir, exts) -> resumable, size-verified download
    backup_all(cam, dst, progress)-> everything: captures, I: root files, and the
                                     A:/B:/C: system files incl. per-unit calibration
    delete_capture(cam, cap, verified_dir) -> deletes on the camera ONLY when every
                                     file is present locally with the right size
"""
from __future__ import annotations
import os
import re
import time
from dataclasses import dataclass, field

DIR_RE = re.compile(r"([A-Za-z0-9_]+\.[A-Za-z0-9]+)\s+\([^)]*\)\s+(\d+)")
# The monitor's `dir` output is interleaved with the firmware's own debug log
# ("[00000173.334761] <ESC>[34m[Wifi] canceling idle timeout\r\n<ESC>[m"), which
# can land in the middle of a listing line. Remove each whole log message (from
# its timecode to its line end) so the listing line around it joins back up.
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_LOGMSG = re.compile(r"\[\d{8}\.\d{6}\][^\n]*\n?")


def clean_listing(txt: str) -> str:
    return _LOGMSG.sub("", _ANSI.sub("", txt))


# The monitor shell keeps a current directory between commands, so relative
# paths depend on whatever ran before (verified on hardware: after `dir DCIM`
# the shell sits in \DCIM and `dir DCIM\100PHOTO` fails). Always use I:\ paths.
ROOT = "I:\\DCIM"


FOLDER_RE = re.compile(r"\b(\d{3}[A-Z]{5})\b")
STEM_RE = re.compile(r"^(IMG_\d{4})\.(\w+)$", re.I)
# The only paths delete_capture will ever pass to `del`.
DELETABLE = re.compile(r"^I:\\DCIM\\\d{3}[A-Z]{5}\\IMG_\d{4}\.[A-Z0-9]{3}$")

CAPTURE_EXTS = ("RAW", "TXT", "JPG", "STK", "INF", "128", "133", "048")


@dataclass
class Capture:
    folder: str
    stem: str
    files: dict = field(default_factory=dict)      # EXT -> size on camera

    @property
    def key(self):
        return f"{self.folder}/{self.stem}"

    def cam_path(self, ext: str) -> str:
        return f"I:\\DCIM\\{self.folder}\\{self.stem}.{ext}"

    @property
    def is_lightfield(self):
        return "RAW" in self.files and "TXT" in self.files


def folders(cam):
    txt = clean_listing(cam.shell(f"dir {ROOT}"))
    return sorted(set(FOLDER_RE.findall(txt))) or ["100PHOTO"]


def list_folder(cam, folder, passes=2):
    """[(name, size)] for a DCIM subfolder.

    The UART occasionally drops characters (seen: 'IMG_0020.STK' arriving as
    'RAWMG_0020.STK'), so the folder is listed `passes` times and the results
    merged; names that don't look like camera files are ignored downstream.
    """
    seen = {}
    for _ in range(max(1, passes)):
        txt = clean_listing(cam.shell(f"dir {ROOT}\\{folder}"))
        if "can't change" in txt.lower():
            raise RuntimeError(f"camera could not open {ROOT}\\{folder}")
        for m in DIR_RE.finditer(txt):
            seen[m.group(1)] = max(seen.get(m.group(1), 0), int(m.group(2)))
    return sorted(seen.items())


def list_captures(cam, since=None):
    """Every capture on the card, or only those in folders >= `since`.

    New shots land in the newest folder (or a later one if the camera starts
    a new folder), so a shot only needs `since=newest_folder(cam)`: listing
    one folder takes ~1.8 s against ~6.4 s for three (measured 2026-12-07)."""
    caps = {}
    for fo in folders(cam):
        if since is not None and fo < since:
            continue
        for name, size in list_folder(cam, fo):
            m = STEM_RE.match(name)
            if not m:
                continue
            stem, ext = m.group(1).upper(), m.group(2).upper()
            caps.setdefault((fo, stem), Capture(fo, stem)).files[ext] = size
    return [caps[k] for k in sorted(caps)]


# Every A:/B:/C: path the stock firmware names (the research repo's
# re/system_paths.txt, 2026-12-06). This is NOT every file: the test camera has 190
# files on C: and this list names 21 of them (found 2027-01-01: 61 of the 62 factory
# white images in C:\T1CALIB and the lens grid maps were missing from backups). So
# backup_system lists the camera's folders; these paths tell it where else to look,
# and are the fallback for a drive that can't be listed. The LOAD_CALIBRATION
# "calibration.bin" request is never used: it crashes the camera (see
# capture.download_calibration). Reading files is a plain download.
SYSTEM_PATHS = (
    r'A:\FIRMWARE.TXT', r'A:\MODELS\MODEL.TXT', r'A:\AE.BIN', r'A:\AF.BIN',
    r'A:\AGC.BIN', r'A:\AGC1.BIN', r'A:\AGCCFG.BIN', r'A:\AWBCFG.BIN',
    r'A:\AWBSETTINGS.BIN', r'A:\DLUT.BIN', r'A:\Eps_GCPN.BIN', r'A:\Eps_XSCL.BIN',
    r'A:\GAMMADDE1.BIN', r'A:\MEDIAFORMAT.BIN', r'A:\Main.sort.adr',
    r'A:\Main.sort.oft', r'A:\Main.sort.str', r'A:\Main.sort.txt', r'A:\StrEng.bst',
    r'A:\TG.BIN', r'A:\TG1.BIN', r'A:\TGCFG.BIN', r'A:\UsbDevDesc.BIN',
    r'A:\UsbMSInqStr.BIN', r'A:\UsbModeDesc.BIN', r'A:\UsbStrings.BIN', r'A:\YLUT.BIN',
    r'A:\freetype2.ttf', r'B:\ASERIAL.TXT', r'B:\BIPOS.TXT', r'B:\CALREFSHA1.TXT',
    r'B:\CLEANBOOT.MRK', r'B:\FSCK.LOG', r'B:\FSCORRUPTED.MRK', r'B:\HWSERIAL.TXT',
    r'B:\LENSODOMETER.TXT', r'B:\LENSSTATE.TXT', r'B:\MALFUNCTION.MRK',
    r'B:\ONEMETERFOCUS.TXT', r'B:\SENSOR_CONFIG.TXT', r'B:\SETTINGS.TXT',
    r'B:\STATE.TXT', r'B:\T2CALIB\BIPOS.BIN', r'B:\USBISNOTCD.MRK', r'B:\USER.TXT',
    r'C:\B1CALIB\TIMESTAMP.TXT', r'C:\CALIB\HISTORY.TXT', r'C:\CALIB\SERIAL.TXT',
    r'C:\D1CALIB\SERIAL.TXT', r'C:\DEVICES\ACCELEROMETER.TXT',
    r'C:\DEVICES\BOARDS.TXT', r'C:\DEVICES\CAPSLIDER.TXT', r'C:\DEVICES\COLOR.TXT',
    r'C:\DEVICES\EMMC.TXT', r'C:\DEVICES\GASGAUGE.TXT', r'C:\DEVICES\LENS.TXT',
    r'C:\DEVICES\MLA.TXT', r'C:\DEVICES\SENSOR.TXT', r'C:\DEVICES\THERMISTORS.TXT',
    r'C:\DEVICES\TOUCHPANEL.TXT', r'C:\DEVICES\WIFI.TXT',
    r'C:\L50CALIB\MLACALIBRATION.TXT', r'C:\T1CALIB\MLACALIBRATION.TXT',
    r'C:\T1CALIB\MOD_0002.RAW', r'C:\T2CALIB\BIPOS.TXT', r'C:\T2CALIB\HOTPIXEL.BIN',
    r'C:\T2CALIB\HOTPIXEL.RAW', r'C:\T2CALIB\HOTPIXEL.TXT', r'C:\CSHLUT0.BIN',
    r'C:\LSCLUT.BIN', r'A:\media\default.bin', r'A:\media\glycerin.bin',
    r'B:\wifi\settings.txt',
)


def fetch(cam, cam_path, dst, expect=None, retries=3, progress=None):
    """Download one file, skipping it if already present at the expected size.
    progress: optional progress(bytes so far, total bytes)."""
    if expect is not None and os.path.exists(dst) and os.path.getsize(dst) == expect:
        return "skip", expect
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    for attempt in range(retries):
        try:
            data = (cam.download_file(cam_path, progress=progress) if progress
                    else cam.download_file(cam_path))
            if expect is None or len(data) == expect:
                tmp = dst + ".part"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, dst)
                return ("ok" if attempt == 0 else "ok-retry"), len(data)
        except Exception:                           # noqa: BLE001
            time.sleep(0.5)
    return "FAIL", 0


def pull(cam, cap: Capture, dst_dir, exts=CAPTURE_EXTS, progress=None):
    results = {}
    for ext in exts:
        if ext not in cap.files:
            continue
        dst = os.path.join(dst_dir, f"{cap.stem}.{ext}")
        results[ext] = fetch(cam, cap.cam_path(ext), dst, expect=cap.files[ext])
        if progress:
            progress(cap, ext, results[ext])
    return results


def verified_locally(cap: Capture, local_dir) -> bool:
    for ext, size in cap.files.items():
        p = os.path.join(local_dir, f"{cap.stem}.{ext}")
        if not (os.path.exists(p) and os.path.getsize(p) == size):
            return False
    return True


def delete_capture(cam, cap: Capture, verified_dir):
    """Delete one capture's files from the camera.

    Refuses unless every file of the capture exists in `verified_dir` at exactly
    the camera's size (i.e. it is backed up). Each path must match DELETABLE.
    """
    if not verified_locally(cap, verified_dir):
        raise RuntimeError(f"{cap.key}: not fully backed up in {verified_dir}; refusing to delete")
    out = []
    for ext in cap.files:
        p = cap.cam_path(ext)
        if not DELETABLE.match(p):
            raise RuntimeError(f"refusing to delete unexpected path {p}")
        out.append(cam.shell(f"del {p}", allow_dangerous=True))
    return "".join(out)


def list_dir(cam, path, passes=2):
    """[(name, size)] of the files (not folders) in an absolute camera path."""
    seen = {}
    for _ in range(max(1, passes)):
        txt = clean_listing(cam.shell(f"dir {path}"))
        if "can't change" in txt.lower():
            raise RuntimeError(f"camera could not open {path}")
        for m in DIR_RE.finditer(txt):
            seen[m.group(1)] = max(seen.get(m.group(1), 0), int(m.group(2)))
    return sorted(seen.items())


def system_local_path(dst, cam_path):
    """Where a system file is kept in a backup: dst/system/<DRIVE>/<path>."""
    drive, rest = cam_path.split(":", 1)
    return os.path.join(dst, "system", drive.upper(), *rest.strip("\\").split("\\"))


SYSTEM_DRIVES = ("A:\\", "B:\\", "C:\\")
_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
MAX_DEPTH, MAX_SYSTEM_FILES = 8, 5000       # stop on a damaged, endless folder tree


def list_system(cam):
    """Every file on the camera's A:, B: and C: drives.

    Returns ({cam_path: size, or None if only the firmware's list names it},
    {folder: why it couldn't be listed}). Starts at each drive's root and at the
    folders of SYSTEM_PATHS, so one unreadable root doesn't hide the rest."""
    files, problems, failed, seen = {}, {}, {}, set()
    found = {d.upper() for d in SYSTEM_DRIVES}      # folders known to be there
    known = sorted({p.rsplit("\\", 1)[0] for p in SYSTEM_PATHS if p.count("\\") > 1})
    todo = [(d, 0) for d in SYSTEM_DRIVES] + [(f, 1) for f in known]
    while todo:
        folder, depth = todo.pop(0)
        if folder.upper() in seen:
            continue
        seen.add(folder.upper())
        try:
            entries = cam.dir_list(folder)
        except Exception as e:                      # noqa: BLE001
            failed[folder] = str(e)
            continue
        for name, size, is_folder in entries:
            path = folder.rstrip("\\") + "\\" + name
            if _BAD_NAME.search(name) or name.strip(". ") == "":
                problems[path] = "unusable name"
            elif is_folder:
                found.add(path.upper())
                if depth < MAX_DEPTH:
                    todo.append((path, depth + 1))
                else:
                    problems[path] = "too deep"
            elif len(files) >= MAX_SYSTEM_FILES:
                problems[folder] = "too many files"
                break
            else:
                files[path] = size
    # a SYSTEM_PATHS folder this camera simply doesn't have is no problem
    problems.update({f: e for f, e in failed.items() if f.upper() in found})
    have = {p.upper() for p in files}
    for p in SYSTEM_PATHS:
        if p.upper() not in have:
            files[p] = None
    return files, problems


def backup_system(cam, dst, progress=None):
    """Copy every file on the A:/B:/C: drives, including this camera's calibration,
    into dst/system/. Returns {cam_path: status}:

        ok, ok-retry   saved now
        skip           already saved
        differs        saved before with another size (the camera rewrites some
                       files as it's used); the saved copy is kept
        missing        named by the firmware but not on this camera
        FAIL           couldn't be read: the backup is not complete
        NOT LISTED     a folder that couldn't be listed: files may be missing
    """
    files, problems = list_system(cam)
    out = {}
    total = len(files) + len(problems)

    def done(path, status):
        out[path] = status
        if progress:
            progress(len(out), total, path, status)
    for path in problems:
        done(path, "NOT LISTED")
    for cam_path, size in files.items():
        local = system_local_path(dst, cam_path)
        if os.path.exists(local):
            same = size is None or os.path.getsize(local) == size
            done(cam_path, "skip" if same else "differs")
        elif size == 0:                             # an empty marker file
            os.makedirs(os.path.dirname(local), exist_ok=True)
            open(local, "wb").close()
            done(cam_path, "ok")
        elif size is None:
            status, n = fetch(cam, cam_path, local, retries=1)
            if status.startswith("ok") and n == 0:
                os.remove(local)
                status = "missing"
            done(cam_path, status)
        else:
            done(cam_path, fetch(cam, cam_path, local, expect=size)[0])
    return out


def system_summary(statuses) -> str:
    """One line on a backup_system result; says so when it isn't complete."""
    v = list(statuses)
    bad, unlisted = v.count("FAIL"), v.count("NOT LISTED")
    saved = sum(s.startswith("ok") for s in v)
    line = f"system files: {saved} saved, {v.count('skip') + v.count('differs')} already there"
    if bad or unlisted:
        line += (f"; NOT COMPLETE: {bad} file(s) couldn't be read, "
                 f"{unlisted} folder(s) couldn't be listed")
    return line


def backup_all(cam, dst, progress=None, system=True, system_progress=None):
    """Full, resumable camera backup into `dst`: one subfolder per DCIM folder,
    every file in the I: root (logs, crash dumps), and, with `system`, every file
    on the A:/B:/C: drives, including this camera's calibration."""
    os.makedirs(dst, exist_ok=True)
    total = 0
    caps = list_captures(cam)
    for i, cap in enumerate(caps):
        res = pull(cam, cap, os.path.join(dst, cap.folder))
        total += sum(n for s, n in res.values() if s.startswith("ok"))
        if progress:
            progress(i + 1, len(caps), cap, res)
    try:
        root = list_dir(cam, "I:\\")
    except RuntimeError:
        root = [("RTCERROR.LOG", None), ("CRASH000.LOG", None)]
    for name, size in root:
        s, n = fetch(cam, f"I:\\{name}", os.path.join(dst, name), expect=size)
        total += n if s.startswith("ok") else 0
    if system:
        for cam_path, s in backup_system(cam, dst, system_progress).items():
            if s.startswith("ok"):
                total += os.path.getsize(system_local_path(dst, cam_path))
    return caps, total

_BAT = {
    "percent": re.compile(r"Battery at\s*-?[\d.]+\s*volts\s*\((-?[\d.]+)\s*%\)"),
    "gauge_percent": re.compile(r"State of Charge:\s*(-?[\d.]+)\s*%"),
    "volts": re.compile(r"Voltage:\s*(-?[\d.]+)\s*V"),
    "amps": re.compile(r"Average Current:\s*(-?[\d.]+)\s*A"),
    "temp_c": re.compile(r"Temperature:\s*(-?[\d.]+)\s*C"),
    "vbus": re.compile(r"Vbus:\s*(\d)"),
}


def parse_rfibat(txt: str) -> dict:
    """Parse the monitor's `rfibat` report (format from the fw 1.0a208 image).

    It prints two charges. "Battery at 3.84 volts (3%)" is what the camera's screen
    shows -> "percent". "State of Charge: 27%" is the gauge chip's figure for the
    whole cell -> "gauge_percent"; the camera holds back the bottom of the cell and
    shows 0% with about 24% left by the gauge (measured 2027-01-01). Use "percent":
    at 15% by the gauge the camera is already below its own 0%. The gauge's figure
    stands in only when the first line is missing or out of range.
    Also "Vbus: %d;" (USB power), current, voltage and temperature.
    """
    out = {}
    t = clean_listing(txt)
    for k, rx in _BAT.items():
        m = rx.search(t)
        if m:
            out[k] = float(m.group(1))
    if not 0 <= out.get("percent", -1) <= 100:      # 123% means it has no reading
        out.pop("percent", None)
        if "gauge_percent" in out:
            out["percent"] = out["gauge_percent"]
    if "vbus" in out:
        out["usb_power"] = out.pop("vbus") == 1
    if "amps" in out:
        out["charging"] = out["amps"] > 0.01
    return out


def battery_status(cam) -> dict:
    """Battery state via `rfibat` (read-only; the same command the camera's UI uses)."""
    return parse_rfibat(cam.shell("rfibat"))


LOW_BATTERY = 15          # percent, as on the camera's screen: below this, never hold the camera awake


def awake_ok(st: dict) -> bool:
    """May Studio keep pausing the camera's idle power-off?

    No when the battery is under LOW_BATTERY and not charging. A camera held
    awake on a USB port that supplies less than it draws still runs flat (seen
    2026-12-07: left connected overnight, it reached 0% and shut off). Unknown
    battery state doesn't block.
    """
    if not st or st.get("percent") is None:
        return True
    return st["percent"] >= LOW_BATTERY or bool(st.get("charging"))


def describe_battery(st: dict) -> str:
    if not st or "percent" not in st:
        return "unknown"
    s = f"{st['percent']:.0f}%"
    if st.get("charging"):
        s += " · charging"
    elif st.get("usb_power") and st.get("amps", 0) < -0.01:
        s += " · on USB but draining"
    elif st.get("usb_power"):
        s += " · on USB power"
    if "volts" in st:
        s += f" · {st['volts']:.2f} V"
    return s


# ---- clock & idle (verified on fw 1.0a208) ---------------------------------

_TS = re.compile(r"timestamp\s*=\s*(\d+)")
# The F01's RTC restarts at 2011-01-01 when it loses power; photos taken then are
# stamped 2011 (seen on a real unit). Anything before this is "not set".
CLOCK_UNSET_BEFORE = 1325376000          # 2012-01-01T00:00:00Z


def camera_time(cam):
    """The camera's RTC as Unix seconds (UTC), via `rfigettimestamp`, or None."""
    m = _TS.search(clean_listing(cam.shell("rfigettimestamp")))
    return int(m.group(1)) if m else None


def set_camera_time(cam, unix_seconds=None):
    """Set the camera RTC (UTC Unix seconds; default: now). Returns the read-back."""
    import time as _t
    t = int(_t.time() if unix_seconds is None else unix_seconds)
    cam.shell(f"rfisettimestamp {t}")
    return camera_time(cam)


def sync_clock(cam, tolerance=120):
    """Set the camera clock from this PC if it is off by more than `tolerance` s.

    Returns (before, after, changed). Photos record the RTC as their capture
    time, so a reset clock means every new photo is dated 2011.
    """
    import time as _t
    before = camera_time(cam)
    now = int(_t.time())
    if before is not None and abs(before - now) <= tolerance:
        return before, before, False
    after = set_camera_time(cam, now)
    return before, after, True


def set_idle_timeout(cam, enabled: bool):
    """Turn the camera's idle power-off on/off (`rfiidle`). RAM only: a camera
    restart re-enables it. Studio disables it while connected so Wi-Fi stays up."""
    return clean_listing(cam.shell(f"rfiidle {1 if enabled else 0}")).strip()


def battery_percent(raw: bytes):
    """Best-effort battery reading. Returns a float 0-100 or None (format NEEDS-HW)."""
    txt = raw.rstrip(b"\x00").decode("latin-1", "replace").strip()
    m = re.search(r"(\d+(?:\.\d+)?)", txt)
    if m:
        v = float(m.group(1))
        return v if 0 <= v <= 100 else None
    return None


def storage_free(cam):
    """Free bytes on I: from the `dir I:\\` footer, or None."""
    txt = clean_listing(cam.shell("dir I:\\"))
    # fw 1.0a208 footer: "4 Dir(s)  Free bytes:  5586747392"
    m = re.search(r"Free bytes:\s*([\d,]+)", txt, re.I) or \
        re.search(r"([\d,]+)\s+bytes\s+free", txt, re.I)
    return int(m.group(1).replace(",", "")) if m else None
