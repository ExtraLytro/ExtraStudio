"""Camera-management operations shared by scripts and ExtraLytro Studio.

Works with either LytroClient (Wi-Fi) or LytroUSBClient (USB): only the public
client API (shell, download_file, battery, info) is used.

    folders(cam)                  -> ['100PHOTO', ...]
    list_captures(cam)            -> [Capture(folder, stem, files={ext: size})]
    pull(cam, cap, dst_dir, exts) -> resumable, size-verified download
    backup_all(cam, dst, progress)-> everything (captures, logs, calibration)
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


def list_captures(cam):
    caps = {}
    for fo in folders(cam):
        for name, size in list_folder(cam, fo):
            m = STEM_RE.match(name)
            if not m:
                continue
            stem, ext = m.group(1).upper(), m.group(2).upper()
            caps.setdefault((fo, stem), Capture(fo, stem)).files[ext] = size
    return [caps[k] for k in sorted(caps)]


def fetch(cam, cam_path, dst, expect=None, retries=3):
    """Download one file, skipping it if already present at the expected size."""
    if expect is not None and os.path.exists(dst) and os.path.getsize(dst) == expect:
        return "skip", expect
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    for attempt in range(retries):
        try:
            data = cam.download_file(cam_path)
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


def backup_all(cam, dst, progress=None, calib=True):
    """Full, resumable camera backup into `dst` (one subfolder per DCIM folder)."""
    os.makedirs(dst, exist_ok=True)
    total = 0
    caps = list_captures(cam)
    for i, cap in enumerate(caps):
        res = pull(cam, cap, os.path.join(dst, cap.folder))
        total += sum(n for s, n in res.values() if s.startswith("ok"))
        if progress:
            progress(i + 1, len(caps), cap, res)
    for name in ("RTCERROR.LOG", "CRASH000.LOG"):
        fetch(cam, f"I:\\{name}", os.path.join(dst, name))
    cpath = os.path.join(dst, "calibration.bin")
    if calib and hasattr(cam, "_send") and not os.path.exists(cpath):   # Wi-Fi only
        from . import capture as capmod
        for _ in range(3):                           # best-effort; .TXTs carry calib
            try:
                capmod.download_calibration(cam, cpath)
                break
            except Exception:                        # noqa: BLE001
                time.sleep(0.5)
    return caps, total


_BAT = {
    "percent": re.compile(r"State of Charge:\s*(-?[\d.]+)\s*%"),
    "volts": re.compile(r"Voltage:\s*(-?[\d.]+)\s*V"),
    "amps": re.compile(r"Average Current:\s*(-?[\d.]+)\s*A"),
    "temp_c": re.compile(r"Temperature:\s*(-?[\d.]+)\s*C"),
    "vbus": re.compile(r"Vbus:\s*(\d)"),
}


def parse_rfibat(txt: str) -> dict:
    """Parse the monitor's `rfibat` gas-gauge report.

    Format from the fw 1.0a208 image: "Average Current: %f A State of Charge:
    %.0f%% Voltage: %f V Temperature: %f C", plus "Vbus: %d;" (USB power). The
    firmware's own Lua reads the same fields for its battery icon.
    """
    out = {}
    t = clean_listing(txt)
    for k, rx in _BAT.items():
        m = rx.search(t)
        if m:
            out[k] = float(m.group(1))
    if "vbus" in out:
        out["usb_power"] = out.pop("vbus") == 1
    if "amps" in out:
        out["charging"] = out["amps"] > 0.01
    return out


def battery_status(cam) -> dict:
    """Battery state via `rfibat` (read-only; the same command the camera's UI uses)."""
    return parse_rfibat(cam.shell("rfibat"))


def describe_battery(st: dict) -> str:
    if not st or "percent" not in st:
        return "unknown"
    s = f"{st['percent']:.0f}%"
    if st.get("charging"):
        s += " · charging"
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
