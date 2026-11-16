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
# The monitor's `dir` output is interleaved with ANSI colour codes and UART
# timecodes; left in, they garble filenames (verified on hardware, d0b687c).
_ANSI = re.compile(r"\[[0-9;]*m")
_TC = re.compile(r"\[\d{8}\.\d{6}\]")


def clean_listing(txt: str) -> str:
    return _TC.sub("", _ANSI.sub("", txt))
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
    txt = clean_listing(cam.shell("dir DCIM"))
    return sorted(set(FOLDER_RE.findall(txt))) or ["100PHOTO"]


def list_folder(cam, folder):
    """[(name, size)] for a DCIM subfolder; deduped, keeping the largest size seen."""
    txt = clean_listing(cam.shell(f"dir DCIM\\{folder}"))
    seen = {}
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
    m = re.search(r"([\d,]+)\s+bytes\s+free", txt, re.I)
    return int(m.group(1).replace(",", "")) if m else None
