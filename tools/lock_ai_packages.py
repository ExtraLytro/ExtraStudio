"""Rebuild extralytro/ai_packages.json: the exact wheels the packaged app may download.

Resolves each target with uv, then records every wheel's URL, size, SHA-256 and
unpacked size. Only torch and torchvision come from PyTorch's own index: it also
hosts very old copies of requests, urllib3 and others. Those are never downloaded in full.
AMD's index gives neither metadata nor checksums, so uv downloads all its packages (several
GB for each system) into its cache to work them out.

    python -m pip install uv packaging
    python tools/lock_ai_packages.py                # every target
    python tools/lock_ai_packages.py win-cuda       # only these; the rest stay as they are
"""
import concurrent.futures
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.parse
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from packaging import tags, utils  # noqa: E402

from extralytro import aiparts  # noqa: E402

PYTHON = "3.12"                              # the packaged builds' Python (build.yml)
FROM_APP = {"numpy", "pillow"}               # bundled; a second copy would clash
TORCH = [aiparts.TORCH, aiparts.VISION]
TORCH_126 = [aiparts.TORCH_126, aiparts.VISION_126]
XPU = [*TORCH, "triton-xpu"]                 # triton-xpu is only on PyTorch's index
_R = aiparts.ROCM
ROCM = [f"{TORCH[0]}+rocm{_R}", f"{TORCH[1]}+rocm{_R}", f"rocm[libraries]=={_R}",
        "rocm-bootstrap", f"rocm-sdk-core=={_R}", f"rocm-sdk-libraries=={_R}",
        *(f"amd-torch-device-{g}" for g in ("gfx110x", "gfx115x", "gfx12-0")),
        *(f"{p}-device-{g}" for g in aiparts.ROCM_GPUS
          for p in ("amd-torch", "amd-torchvision", "rocm-sdk"))]
TARGETS = {                                  # uv platform, torch index, torch and extras
    "win-cuda": ("x86_64-pc-windows-msvc", aiparts.CUDA_INDEX, TORCH),
    "win-cuda126": ("x86_64-pc-windows-msvc", aiparts.CUDA126_INDEX, TORCH_126),
    "win-rocm": ("x86_64-pc-windows-msvc", aiparts.ROCM_INDEX, ROCM),
    "win-xpu": ("x86_64-pc-windows-msvc", aiparts.XPU_INDEX, XPU),
    "win-cpu": ("x86_64-pc-windows-msvc", None, TORCH),
    "linux-cuda": ("x86_64-manylinux_2_28", aiparts.CUDA_INDEX, TORCH),
    "linux-cuda126": ("x86_64-manylinux_2_28", aiparts.CUDA126_INDEX, TORCH_126),
    "linux-rocm": ("x86_64-manylinux_2_28", aiparts.ROCM_INDEX, [*ROCM, "triton"]),
    "linux-cpu": ("x86_64-manylinux_2_28", aiparts.CPU_INDEX, TORCH),
    "mac-mps": ("aarch64-apple-darwin", None, TORCH),
}


def resolve(platform, index, torch):
    deps = [*torch, aiparts.TRANSFORMERS, aiparts.EINOPS, "numpy", "pillow"]
    text = (f'[project]\nname = "x"\nversion = "0"\nrequires-python = ">={PYTHON}"\n'
            f"dependencies = {json.dumps(deps)}\n")
    if index:
        names = [re.match(r"[\w-]+", t)[0] for t in torch]
        text += ('[tool.uv.sources]\n' + "".join(f'{n} = {{index = "torch"}}\n' for n in names)
                 + f'[[tool.uv.index]]\nname = "torch"\nurl = "{index}"\nexplicit = true\n')
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "pyproject.toml"), os.path.join(d, "pylock.toml")
        with open(src, "w", encoding="utf-8") as f:
            f.write(text)
        subprocess.run([sys.executable, "-m", "uv", "pip", "compile", src, "-q",
                        "--python-version", PYTHON, "--python-platform", platform,
                        "--only-binary", ":all:", "--no-binary", "rocm", "--prerelease", "if-necessary-or-explicit",
                        "--format", "pylock.toml", "-o", out], check=True,
                       # torch's Mac wheels need macOS 14; uv assumes an older one
                       env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": "14.0"})
        with open(out, "rb") as f:
            return tomllib.load(f)["packages"]


class Remote(io.RawIOBase):
    """Just enough of a seekable file for zipfile to read a wheel's index over HTTP."""

    def __init__(self, url):
        self.url, self.pos = url, 0
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"),
                                    timeout=30) as r:
            self.size = int(r.headers["Content-Length"])

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off + (0, self.pos, self.size)[whence]
        return self.pos

    def readinto(self, b):
        n = min(len(b), self.size - self.pos)
        if n <= 0:
            return 0
        req = urllib.request.Request(
            self.url, headers={"Range": f"bytes={self.pos}-{self.pos + n - 1}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        b[:len(data)] = data
        self.pos += len(data)
        return len(data)


def wheel_tags(target):
    """Wheel tags the packaged build on this target accepts, best first."""
    if target.startswith("win"):
        plats = ["win_amd64"]
    elif target.startswith("mac"):
        plats = list(tags.mac_platforms((14, 0), "arm64"))
    else:                                    # glibc 2.28 and older, like the uv platform
        plats = ([f"manylinux_2_{n}_x86_64" for n in range(28, 4, -1)]
                 + ["manylinux2014_x86_64", "manylinux2010_x86_64", "manylinux1_x86_64",
                    "linux_x86_64"])
    ver = tuple(map(int, PYTHON.split(".")))
    return [*tags.cpython_tags(ver, platforms=plats),
            *tags.compatible_tags(ver, "cp%d%d" % ver, plats)]


def filename(wheel):
    return urllib.parse.unquote(wheel["url"].rsplit("/", 1)[1])


def url_of(wheel):
    """PyTorch's index answers with a CDN alias; pin the documented host instead."""
    return wheel["url"].replace("//download-r2.pytorch.org/", "//download.pytorch.org/")


def gpus_of(name):
    """The chips an AMD package is for, or None when every chip needs it."""
    m = re.search(r"-device-(gfx[\w-]+)$", name)
    if not m:
        return None
    prefix = {"gfx110x": "gfx110", "gfx115x": "gfx115", "gfx12-0": "gfx120"}.get(m[1])
    return [g for g in aiparts.ROCM_GPUS if (g.startswith(prefix) if prefix else g == m[1])]


def read_sha256(url):
    h = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60) as r:
        while block := r.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def sdist_entry(pkg):
    url = pkg["sdist"]["url"]
    with urllib.request.urlopen(url, timeout=60) as r:
        data = r.read()
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        unpacked = sum(i.size for i, _ in aiparts.sdist_members(t))
    return {"name": pkg["name"], "version": pkg["version"], "file": filename(pkg["sdist"]),
            "url": url, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "unpacked": unpacked}


def entry(pkg, order, known):
    if "wheels" not in pkg:
        return sdist_entry(pkg)
    rank = {t: n for n, t in enumerate(order)}
    fits = [(min(rank[t] for t in ok), w["url"], w) for w in pkg["wheels"]
            if (ok := utils.parse_wheel_filename(filename(w))[3] & rank.keys())]
    if not fits:
        raise SystemExit(f"no usable wheel for {pkg['name']} {pkg['version']}")
    wheel = min(fits)[2]
    remote = Remote(url_of(wheel))
    with zipfile.ZipFile(io.BufferedReader(remote, 1 << 20)) as z:
        unpacked = sum(i.file_size for i, _ in aiparts.members(z))
    url = url_of(wheel)
    sha = wheel.get("hashes", {}).get("sha256") or known.get((url, remote.size))
    out = {"name": pkg["name"], "version": pkg["version"], "file": filename(wheel),
           "url": url, "size": remote.size, "sha256": sha or read_sha256(url),
           "unpacked": unpacked}
    gpus = gpus_of(pkg["name"])
    return out if gpus is None else {**out, "gpus": gpus}


def main():
    todo = {t: TARGETS[t] for t in sys.argv[1:] or TARGETS}
    old = aiparts.load_manifest()["targets"]
    known = {(p["url"], p["size"]): p["sha256"] for pkgs in old.values() for p in pkgs}
    kept = {t: p for t, p in old.items() if t in TARGETS and t not in todo}
    out = {"python": PYTHON, "targets": kept}
    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        locks = dict(zip(todo, pool.map(lambda t: resolve(*t), todo.values())))
        for target, pkgs in locks.items():
            order = wheel_tags(target)
            got = list(pool.map(lambda p, order=order: entry(p, order, known),
                                [p for p in pkgs if p["name"] not in FROM_APP]))
            got.sort(key=lambda p: -p["size"])
            out["targets"][target] = got
            for t in [f"{target}-{g}" for g in aiparts.ROCM_GPUS] if "rocm" in target else [target]:
                one = aiparts.packages(out, t)
                print(f"{t}: {len(one)} packages, download "
                      f"{aiparts.human(aiparts.download_size(one))}, on disk "
                      f"{aiparts.human(aiparts.unpacked_size(one))}")
    with open(aiparts.MANIFEST, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, indent=1)
        f.write("\n")


if __name__ == "__main__":
    main()
