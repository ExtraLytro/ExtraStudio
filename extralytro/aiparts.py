"""Hardware-matched AI parts: detection, package choice, download, install, removal.

The packaged app leaves torch and transformers out (hundreds of MB, and a different
build per GPU type). This module lets it add them later, without pip or Python:

    target = choose_target(detect())        # "win-cuda", "win-rocm-gfx1201", ...
    install(root, target)                   # download, verify, unpack, try out
    activate(root)                          # put them on sys.path

`ai_packages.json` pins every wheel per target by URL, size and SHA-256 (made by
tools/lock_ai_packages.py). AMD's set is one target, "win-rocm" or "linux-rocm", whose
packages for a single kind of card carry a "gpus" list; "win-rocm-gfx1201" picks from it. A wheel is only unpacked after its hash matches, and the
parts only count as installed after a separate process has loaded them, so a crash
in a native library can't take the app down. numpy and Pillow come from the app:
the parts go last on sys.path and must not bring a second copy.

Standard library only: tools/install_deps.py uses the detection and the version pins
before anything else is installed.
"""
from __future__ import annotations
import errno
import glob
import hashlib
import importlib
import json
import logging
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile

log = logging.getLogger("extralytro.aiparts")

# 2.15.0 is the newest torch that AMD builds for Windows. Keep every back-end at 2.13 or
# later: older ones have known vulnerabilities.
TORCH = "torch==2.15.0"
VISION = "torchvision==0.29.2"
TRANSFORMERS = "transformers>=5.27.1,<6"
EINOPS = "einops"
CUDA_INDEX = "https://download.pytorch.org/whl/cu132"
CPU_INDEX = "https://download.pytorch.org/whl/cpu"
XPU_INDEX = "https://download.pytorch.org/whl/xpu"
# CUDA 13 needs a GTX 16 / RTX 20 or newer (compute capability 7.5) and driver 580. Older
# cards and drivers get CUDA 12.6, which torch 2.14 was the last to be built for.
TORCH_126 = "torch==2.14.1"
VISION_126 = "torchvision==0.29.1"
CUDA126_INDEX = "https://download.pytorch.org/whl/cu126"
CUDA_DRIVER = 580
# AMD's own builds: PyTorch's index has them for Linux only
ROCM = "10.2.0"
ROCM_INDEX = "https://stable.repo.amd.com/rocm/whl-next/"
# the chips AMD builds for, graphics cards before the ones built into a processor. Left
# out: gfx1036, the two-core graphics in desktop Ryzens, slower than the processor.
ROCM_GPUS = ("gfx1201", "gfx1200", "gfx1100", "gfx1101", "gfx1102", "gfx1030", "gfx1031",
             "gfx1032", "gfx1034", "gfx1010", "gfx1011", "gfx1012",
             "gfx1151", "gfx1150", "gfx1152", "gfx1153", "gfx1103", "gfx1035", "gfx1033")

MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_packages.json")
DEFAULT_ROOT = os.path.join(os.path.expanduser("~"), ".extralytro", "ai")
LABELS = {"cuda": "NVIDIA (CUDA)", "cuda126": "NVIDIA, older card or driver (CUDA 12.6)",
          "rocm": "AMD Radeon (ROCm)", "xpu": "Intel Arc (XPU)", "mps": "Apple GPU (MPS)",
          "cpu": "Processor only (slow)",
          # sets from v0.1.0-alpha.1 that may still be installed
          "directml": "DirectML (no longer supported)", "cuda128": "NVIDIA RTX 50 (CUDA 12.8)"}
INFO = "installed.json"                  # written last: a folder without it isn't complete
REMOVE = "remove-me"                     # marker: delete this folder at the next start
CHECK_FLAG = "--ai-check"
KFD = "/sys/class/kfd/kfd/topology/nodes/*/properties"          # Linux: AMD's driver
DRM = "/sys/class/drm/card*/device/vendor"
# Arc A, Arc B, and the Arc graphics in Core Ultra: Meteor/Arrow Lake-H, Lunar, Panther
ARC_IDS = re.compile("0x(56|e2|7d55|7d51|7dd1|7dd5|64|b0)")
CHUNK = 1 << 20
TIMEOUT = 30
MARGIN = 200 << 20                       # keep this much disk free


class PartsError(RuntimeError):
    """A failure with a message meant for the user."""


class Cancelled(Exception):
    """The user stopped the install. Finished and partial downloads are kept."""


# ---------------------------------------------------------------------------
# hardware

def _run(cmd, timeout):
    # no console window: the packaged app has none of its own
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                          stdin=subprocess.DEVNULL, timeout=timeout, creationflags=flags)


def has_nvidia():
    if shutil.which("nvidia-smi"):
        try:
            return _run(["nvidia-smi", "-L"], 15).returncode == 0
        except Exception:            # noqa: BLE001
            return False
    return False


def gpu_names():
    if sys.platform != "win32":
        return []
    try:
        full = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                            "WindowsPowerShell", "v1.0", "powershell.exe")
        ps = shutil.which("powershell") or full       # some PCs have a damaged PATH
        out = _run([ps, "-NoProfile", "-Command",
                    "Get-CimInstance Win32_VideoController | "
                    "Select-Object -ExpandProperty Name"], 20).stdout
        return [l.strip() for l in out.splitlines() if l.strip()]
    except Exception:                # noqa: BLE001
        return []


def cuda_capability():
    """Highest compute capability nvidia-smi reports (8.6 for an RTX 30), or None."""
    try:
        out = _run(["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"], 15)
        return max(float(l) for l in out.stdout.split())
    except Exception:                # noqa: BLE001
        return None


def nvidia_driver():
    """The driver's main version (580), or None."""
    try:
        out = _run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], 15)
        return int(out.stdout.split()[0].split(".")[0])
    except Exception:                # noqa: BLE001
        return None


def amd_chips():
    """AMD's names for the graphics chips here, like "gfx1201" for an RX 9070 XT."""
    if sys.platform == "win32":
        try:                                 # comes with AMD's driver
            exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                               "clinfo.exe")
            return re.findall(r"^\s*Name:\s*(gfx[0-9a-f]+)\b", _run([exe], 20).stdout, re.M)
        except Exception:            # noqa: BLE001
            return []
    out = []
    for path in sorted(glob.glob(KFD)):
        try:
            with open(path) as f:
                n = int(re.search(r"^gfx_target_version (\d+)", f.read(), re.M)[1])
        except (OSError, TypeError):
            continue
        if n:                                # 0 is the processor; 120001 is gfx1201
            out.append(f"gfx{n // 10000}{n // 100 % 100:x}{n % 100:x}")
    return out


def rocm_gpu(chips):
    """The best of these chips that AMD's torch runs on, or None."""
    return next((g for g in ROCM_GPUS if g in chips), None)


def has_intel_arc(names):
    """Intel's torch needs Arc graphics: the cards, or the ones in a Core Ultra."""
    if sys.platform == "win32":
        return any(re.search(r"\bintel\b.*\barc\b", n, re.I) for n in names)
    for path in glob.glob(DRM):
        try:
            with open(path) as f, open(os.path.join(os.path.dirname(path), "device")) as g:
                if f.read().strip() == "0x8086" and ARC_IDS.match(g.read().strip().lower()):
                    return True
        except OSError:
            continue
    return False


def detect():
    nvidia, names = has_nvidia(), gpu_names()
    return {"system": sys.platform, "machine": platform.machine().lower(), "nvidia": nvidia,
            "cuda_cap": cuda_capability() if nvidia else None,
            "driver": nvidia_driver() if nvidia else None, "gpus": names,
            "amd": rocm_gpu(amd_chips()), "intel": has_intel_arc(names)}


def available_targets(hw):
    """Every target this PC can use, best first. Empty when there are none."""
    system, machine = hw["system"], hw["machine"]
    x64 = machine in ("amd64", "x86_64")
    cap, driver = hw.get("cuda_cap"), hw.get("driver")
    found = []
    if hw["nvidia"]:
        if cap is None or 5.0 <= cap < 7.5 or cap < 10.0 and (driver or 0) < CUDA_DRIVER:
            found.append("cuda126")          # (a very old driver doesn't report cap)
        elif 7.5 <= cap < 13.0:              # RTX 50 has no older set, whatever its driver
            found.append("cuda")
    if hw.get("amd"):
        found.append(f"rocm-{hw['amd']}")
    if hw.get("intel"):
        found.append("xpu")
    if x64 and (system == "win32" or system.startswith("linux")):
        return [f"{'win' if system == 'win32' else 'linux'}-{b}" for b in [*found, "cpu"]]
    if system == "darwin" and machine == "arm64":
        return ["mac-mps"]
    return []                            # Intel Macs have no torch wheels; ARM isn't set up


def choose_target(hw):
    return next(iter(available_targets(hw)), None)


def offered_targets(hw, manifest):
    """The available ones that the packaged app can download. Intel on Linux isn't one:
    its libraries only load from a real Python environment."""
    return [t for t in available_targets(hw) if packages(manifest, t)]


def backend(target):
    """"cuda", "rocm"...: "win-rocm-gfx1201" without the system and the chip."""
    return target.split("-")[1]


# ---------------------------------------------------------------------------
# manifest

def load_manifest(path=MANIFEST):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def packages(manifest, target):
    """The target's packages; empty when this version of the app has no such set."""
    system, back, *gpu = target.split("-")
    return [p for p in manifest["targets"].get(f"{system}-{back}", [])
            if "gpus" not in p or gpu and gpu[0] in p["gpus"]]


def lock_id(pkgs):
    """Changes when any package of the target changes."""
    return hashlib.sha256("".join(sorted(p["sha256"] for p in pkgs)).encode()).hexdigest()[:12]


def python_matches(manifest):
    return manifest["python"] == "%d.%d" % sys.version_info[:2]


def download_size(pkgs):
    return sum(p["size"] for p in pkgs)


def unpacked_size(pkgs):
    return sum(p["unpacked"] for p in pkgs)


def remaining_download(root, pkgs):
    """Bytes still to fetch, counting finished and partial downloads as done."""
    left = 0
    for p in pkgs:
        f = _wheel_path(root, p)
        have = next((os.path.getsize(x) for x in (f, f + ".part") if os.path.exists(x)), 0)
        left += max(0, p["size"] - have)
    return left


def human(n):
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(n, 0) / 1e6:.0f} MB"


# ---------------------------------------------------------------------------
# download

def _ssl_context():
    ctx = ssl.create_default_context()
    try:                                 # the packaged app may not find the system's list
        import certifi
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return ctx


def _open(req):
    return urllib.request.urlopen(req, timeout=TIMEOUT, context=_ssl_context())


def _wheel_path(root, p):
    # the hash keeps same-named wheels from different indexes apart
    return os.path.join(root, "downloads", f"{p['sha256'][:12]}-{p['file']}")


def _hash_file(path, check):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            check()
            h.update(block)
    return h


def _fetch(p, dst, opener, report, check):
    """Fetch one wheel into dst, resuming dst.part. Raises OSError on network trouble
    (the partial file stays) and PartsError when the finished file has the wrong hash."""
    part = dst + ".part"
    have, h = 0, hashlib.sha256()
    if os.path.exists(part):
        have = os.path.getsize(part)
        if have > p["size"]:
            os.remove(part)
            have = 0
        else:
            h = _hash_file(part, check)
    if have < p["size"]:
        req = urllib.request.Request(p["url"], headers={"User-Agent": "ExtraStudio"})
        if have:
            req.add_header("Range", f"bytes={have}-")
        with opener(req) as r:
            if have and getattr(r, "status", 200) != 206:     # server ignored the range
                have, h = 0, hashlib.sha256()
            with open(part, "ab" if have else "wb") as f:
                while block := r.read(CHUNK):
                    check()
                    f.write(block)
                    h.update(block)
                    have += len(block)
                    if have > p["size"]:
                        break
                    report(have)
        if have < p["size"]:
            raise ConnectionError("the connection closed early")
    if have != p["size"] or h.hexdigest() != p["sha256"]:
        os.remove(part)
        raise PartsError(f"{p['name']} didn't match its expected checksum, so it was thrown "
                         "away. Try again; if it keeps happening, something between you and "
                         "the download server is changing the file.")
    report(have)
    os.replace(part, dst)


def _permanent(e):
    if isinstance(e, urllib.error.HTTPError):
        return e.code < 500 and e.code not in (408, 416, 429)
    # disk trouble doesn't go away by asking the server again
    return getattr(e, "errno", None) in (errno.ENOSPC, errno.EACCES, errno.EPERM, errno.EROFS)


def download(root, pkgs, progress=None, check=lambda: None, opener=_open, tries=4,
             wait=time.sleep):
    """Fetch and verify every wheel. Finished ones are kept, so a retry continues."""
    os.makedirs(os.path.join(root, "downloads"), exist_ok=True)
    total, done, paths = download_size(pkgs), 0, []
    for p in pkgs:
        dst = _wheel_path(root, p)

        def report(n, p=p, base=done):
            if progress:
                progress((base + n) / total, f"Downloading {p['name']}: "
                                             f"{human(base + n)} of {human(total)}")

        if os.path.exists(dst) and (os.path.getsize(dst) != p["size"]
                                    or _hash_file(dst, check).hexdigest() != p["sha256"]):
            os.remove(dst)
        for attempt in range(tries):
            check()
            if os.path.exists(dst):
                break
            try:
                _fetch(p, dst, opener, report, check)
            except (OSError, urllib.error.URLError, PartsError) as e:
                log.warning("%s: attempt %d failed: %s", p["file"], attempt + 1, e)
                if isinstance(e, urllib.error.HTTPError) and e.code == 416:
                    _unlink(dst + ".part")
                last = attempt == tries - 1 or _permanent(e)
                if isinstance(e, PartsError):
                    if attempt:                      # one fresh try, then tell the user
                        raise
                elif last:
                    raise PartsError(f"Couldn't download {p['name']}: {e}. What has already "
                                     "arrived is kept, so trying again continues from "
                                     "there.") from e
                else:
                    for _ in range(2 ** attempt * 4):       # 1, 2, 4 s, still cancellable
                        check()
                        wait(0.25)
        done += p["size"]
        report(0, base=done)
        paths.append(dst)
    return paths


def _unlink(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# unpack

def _wanted(name):
    """Where a wheel member goes, or None to leave it out."""
    parts = name.split("/")
    if parts[0].endswith(".data"):
        if parts[1:4] == ["data", "Library", "bin"]:
            parts = parts[2:]            # Intel's DLLs; see _find_dlls
        elif len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
            return None                  # scripts, headers, man pages
        else:
            parts = parts[2:]
    # only needed to compile C++ against torch; 0.8 GB on Windows
    if parts[-1].lower().endswith(".lib") or parts[:2] in (["torch", "include"],
                                                          ["torch", "test"]):
        return None
    return "/".join(parts)


def _safe(dst, name):
    if dst.startswith("/") or "\\" in dst or ":" in dst or ".." in dst.split("/"):
        raise PartsError(f"Unsafe path in a package: {name}")
    return dst


def sdist_members(t):
    """The same for a source package. AMD's "rocm" only comes as one, and is plain Python."""
    return [(i, _safe(i.name.split("/", 2)[2], i.name)) for i in t.getmembers()
            if i.isfile() and i.name.split("/")[1:2] == ["src"] and ".egg-info/" not in i.name]


def members(z):
    """[(ZipInfo, destination)] of the files to unpack from a wheel."""
    out = []
    for i in z.infolist():
        dst = None if i.is_dir() else _wanted(i.filename)
        if dst:
            out.append((i, _safe(dst, i.filename)))
    return out


def unpack(paths, dest, progress=None, check=lambda: None):
    for n, path in enumerate(paths):
        if path.endswith(".tar.gz"):
            with tarfile.open(path) as t:
                for info, name in sdist_members(t):
                    check()
                    out = os.path.join(dest, *name.split("/"))
                    os.makedirs(os.path.dirname(out), exist_ok=True)
                    with t.extractfile(info) as src, open(out, "wb") as f:
                        shutil.copyfileobj(src, f)
            continue
        with zipfile.ZipFile(path) as z:
            todo = members(z)
            size = sum(i.file_size for i, _ in todo) or 1
            seen = 0
            for info, name in todo:
                check()
                out = os.path.join(dest, *name.split("/"))
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with z.open(info) as src, open(out, "wb") as f:
                    while block := src.read(CHUNK):
                        check()
                        f.write(block)
                        seen += len(block)
                if os.name == "posix" and (info.external_attr >> 16) & 0o100:
                    os.chmod(out, 0o755)
                if progress:
                    progress((n + seen / size) / len(paths),
                             f"Unpacking {os.path.basename(path).split('-')[1]}")


# ---------------------------------------------------------------------------
# try the parts out in a separate process

def check_command(folder, result):
    if getattr(sys, "frozen", False):
        return [sys.executable, CHECK_FLAG, folder, result]
    return [sys.executable, "-m", "studio", CHECK_FLAG, folder, result]


def _find_dlls(folder):
    """Intel's packages keep their DLLs where only a pip install would look. They need
    PATH as well: without it Windows can't find libmmd.dll for the others."""
    d = os.path.abspath(os.path.join(folder, "Library", "bin"))
    if sys.platform == "win32" and os.path.isdir(d):
        os.add_dll_directory(d)
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


def check_main(folder, result):
    """Runs inside the separate process: load everything, multiply on the device."""
    import traceback
    out = {"ok": False}
    try:
        sys.path.append(folder)
        _find_dlls(folder)
        import numpy as np
        import torch
        import einops  # noqa: F401
        from transformers import Swin2SRForImageSuperResolution, pipeline  # noqa: F401
        from extralytro.device import describe, get_device, is_cpu
        a = torch.from_numpy(np.ones((64, 64), np.float32))
        assert float((a @ a).sum()) == 64 ** 3
        out.update(ok=True, torch=torch.__version__, device=describe(torch.device("cpu")),
                   gpu=False)
        try:
            dev = get_device()
            if not is_cpu(dev):
                x = a.to(dev)
                conv = torch.nn.functional.conv2d(x[None, None], x[None, None, :3, :3])
                if float((x @ x).sum().cpu()) == 64 ** 3 and float(conv.max().cpu()) == 9:
                    out.update(device=describe(dev), gpu=True)
        except Exception:        # noqa: BLE001
            out["gpu_error"] = traceback.format_exc()
    except BaseException:        # noqa: BLE001
        out["error"] = traceback.format_exc()
    with open(result, "w", encoding="utf-8") as f:
        json.dump(out, f)
    return 0 if out["ok"] else 1


def try_out(folder, check=lambda: None, timeout=300):
    """Load the parts in a separate process. Returns its report; raises PartsError."""
    result = folder + "-check.json"
    _unlink(result)
    p = subprocess.Popen(check_command(folder, result), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        end = time.monotonic() + timeout
        while p.poll() is None:
            check()
            if time.monotonic() > end:
                raise PartsError("The AI parts were downloaded but took too long to start.")
            time.sleep(0.1)
        try:
            with open(result, encoding="utf-8") as f:
                rep = json.load(f)
        except (OSError, ValueError):
            rep = {"ok": False, "error": f"exit code {p.returncode}"}
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        _unlink(result)
    if not rep["ok"]:
        log.error("AI parts failed to load: %s", rep.get("error"))
        reason = rep.get("error", "").strip().splitlines()
        raise PartsError("The AI parts were downloaded but don't work on this PC"
                         + (f" ({reason[-1]})" if reason else "") + ".")
    if rep.get("gpu_error"):
        log.warning("AI parts can't use the GPU: %s", rep["gpu_error"])
    return rep


def install_main(folder, target="auto"):
    """--ai-install: the whole install without a window. Exit code 0 when it worked."""
    last = [""]

    def progress(f, text):
        if text.split(":")[0] != last[0]:            # one line per step
            last[0] = text.split(":")[0]
            print(f"{f:4.0%} {text}", flush=True)

    try:
        if target == "auto":
            target = next(iter(offered_targets(detect(), load_manifest())), "none")
        info = install(folder, target, progress=progress)
        with open(os.path.join(folder, "result.json"), "w", encoding="utf-8") as f:
            json.dump(info, f)
        return 0
    except Exception as e:       # noqa: BLE001
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "result.json"), "w", encoding="utf-8") as f:
            json.dump({"error": f"{type(e).__name__}: {e}"}, f)
        return 1


# ---------------------------------------------------------------------------
# install, activate, remove

def _parts_dirs(root):
    try:
        names = os.listdir(root)
    except OSError:
        return []
    return [os.path.join(root, n) for n in names
            if n.startswith("parts-") and os.path.isdir(os.path.join(root, n))]


def installed(root):
    """Info about the usable parts under root (newest install wins), or None."""
    best = None
    for d in _parts_dirs(root):
        if os.path.exists(os.path.join(d, REMOVE)):
            continue
        try:
            with open(os.path.join(d, INFO), encoding="utf-8") as f:
                info = json.load(f)
            if info["python"] != "%d.%d" % sys.version_info[:2]:
                continue                 # compiled for another Python than this app's
            info["folder"] = d
            if best is None or info["time"] > best["time"]:
                best = info
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return best


def _rename(src, dst):
    for i in range(20):                  # antivirus may still be reading the new files
        try:
            return os.replace(src, dst)
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.25)


def loaded_from():
    """Folder the running app's torch came from, or None."""
    torch = sys.modules.get("torch")
    f = getattr(torch, "__file__", None)
    return os.path.dirname(os.path.dirname(os.path.abspath(f))) if f else None


def _same(a, b):
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == \
        os.path.normcase(os.path.abspath(b))


def _discard(folder):
    """Delete a parts folder, or mark it for the next start if this app uses it.
    Returns True when it's gone."""
    if not _same(folder, loaded_from()):
        # INFO goes first, so an interrupted delete doesn't leave a "usable" folder
        _unlink(os.path.join(folder, INFO))
        shutil.rmtree(folder, ignore_errors=True)
        if not os.path.exists(folder):
            return True
    with open(os.path.join(folder, REMOVE), "w"):
        pass
    return False


def install(root, target, progress=None, cancelled=lambda: False, manifest=None,
            opener=_open, tester=try_out):
    """Download, verify, unpack and try out the parts for target.

    progress(fraction, text). Returns the installed-info dict. Raises Cancelled, or
    PartsError with a message for the user. An existing install stays untouched until
    the new one works."""
    manifest = manifest or load_manifest()
    if not python_matches(manifest):
        raise PartsError(f"The AI parts need a build made with Python {manifest['python']}.")
    pkgs = packages(manifest, target)
    if not pkgs:
        raise PartsError(f"This version of ExtraStudio has no AI parts called {target}.")

    def check():
        if cancelled():
            raise Cancelled

    def stage(lo, hi):
        return lambda f, text: progress(lo + (hi - lo) * f, text) if progress else None

    staging = os.path.join(root, "staging")
    try:
        os.makedirs(root, exist_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
        need = remaining_download(root, pkgs) + unpacked_size(pkgs) + MARGIN
        free = shutil.disk_usage(root).free
        if free < need:
            raise PartsError(f"Not enough disk space in {root}: {human(need)} needed while "
                             f"installing, {human(free)} free. Free some space or choose "
                             "another folder.")
        paths = download(root, pkgs, stage(0, 0.85), check, opener)
        unpack(paths, staging, stage(0.85, 0.95), check)
        if progress:
            progress(0.95, "Trying the AI parts out…")
        rep = tester(staging, check)
        info = {"target": target, "lock": lock_id(pkgs), "python": manifest["python"],
                "time": time.time(), "device": rep.get("device"), "gpu": rep.get("gpu")}
        with open(os.path.join(staging, INFO), "w", encoding="utf-8") as f:
            json.dump(info, f)
        old = _parts_dirs(root)
        final = os.path.join(root, f"parts-{target}-{info['lock']}-{time.time_ns()}")
        _rename(staging, final)
    except OSError as e:
        shutil.rmtree(staging, ignore_errors=True)
        raise PartsError(f"Couldn't install the AI parts in {root}: {e}") from e
    except zipfile.BadZipFile as e:
        shutil.rmtree(staging, ignore_errors=True)
        raise PartsError(f"A downloaded package can't be opened: {e}") from e
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    for d in old:
        _discard(d)
    shutil.rmtree(os.path.join(root, "downloads"), ignore_errors=True)
    info["folder"] = final
    log.info("AI parts installed: %s on %s", target, info["device"])
    return info


def remove(root):
    """Remove the parts and any downloads. Returns False when the running app still
    uses them, in which case cleanup() finishes the job at the next start."""
    shutil.rmtree(os.path.join(root, "downloads"), ignore_errors=True)
    shutil.rmtree(os.path.join(root, "staging"), ignore_errors=True)
    return all([_discard(d) for d in _parts_dirs(root)])


def cleanup(root):
    """At start: finish removals and drop half-made installs."""
    for d in _parts_dirs(root):
        # without INFO it's a removal that was itself cut short
        if (os.path.exists(os.path.join(d, REMOVE))
                or not os.path.exists(os.path.join(d, INFO))):
            _discard(d)
    staging = os.path.join(root, "staging")
    try:                                 # a recent one may belong to another window
        if time.time() - os.path.getmtime(staging) > 86400:
            shutil.rmtree(staging, ignore_errors=True)
    except OSError:
        pass


def activate(root):
    """Make the installed parts importable. Returns their info, or None."""
    info = installed(root)
    if info is None:
        return None
    if info["folder"] not in sys.path:
        sys.path.append(info["folder"])  # last: the app's own numpy and Pillow win
        _find_dlls(info["folder"])
        importlib.invalidate_caches()
    return info


def needs_restart(info):
    """True when the running app already loaded other parts than `info`."""
    return loaded_from() is not None and not _same(loaded_from(), info["folder"])
