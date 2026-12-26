"""Rebuild extralytro/ai_packages.json: the exact wheels the packaged app may download.

Resolves each target with uv, then records every wheel's URL, size, SHA-256 and
unpacked size. Only torch and torchvision come from PyTorch's own index: it also
hosts very old copies of requests, urllib3 and others. Nothing is downloaded in full.

    python -m pip install uv packaging
    python tools/lock_ai_packages.py
"""
import concurrent.futures
import io
import json
import os
import subprocess
import sys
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
TARGETS = {                                  # uv platform, torch index, extra packages
    "win-cuda": ("x86_64-pc-windows-msvc", aiparts.CUDA_INDEX, []),
    "win-directml": ("x86_64-pc-windows-msvc", None, ["torch-directml"]),
    "win-cpu": ("x86_64-pc-windows-msvc", None, []),
    "linux-cuda": ("x86_64-manylinux_2_28", aiparts.CUDA_INDEX, []),
    "linux-cpu": ("x86_64-manylinux_2_28", aiparts.CPU_INDEX, []),
    "mac-mps": ("aarch64-apple-darwin", None, []),
}


def resolve(platform, index, extra):
    deps = [aiparts.TORCH, aiparts.VISION, aiparts.TRANSFORMERS, aiparts.EINOPS,
            "numpy", "pillow", *extra]
    text = (f'[project]\nname = "x"\nversion = "0"\nrequires-python = ">={PYTHON}"\n'
            f"dependencies = {json.dumps(deps)}\n")
    if index:
        text += ('[tool.uv.sources]\ntorch = {index = "torch"}\ntorchvision = {index = "torch"}\n'
                 f'[[tool.uv.index]]\nname = "torch"\nurl = "{index}"\nexplicit = true\n')
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, "pyproject.toml"), os.path.join(d, "pylock.toml")
        with open(src, "w", encoding="utf-8") as f:
            f.write(text)
        subprocess.run([sys.executable, "-m", "uv", "pip", "compile", src, "-q",
                        "--python-version", PYTHON, "--python-platform", platform,
                        "--only-binary", ":all:", "--prerelease", "if-necessary-or-explicit",
                        "--format", "pylock.toml", "-o", out], check=True)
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


def entry(pkg, order):
    rank = {t: n for n, t in enumerate(order)}
    fits = [(min(rank[t] for t in ok), w["url"], w) for w in pkg["wheels"]
            if (ok := utils.parse_wheel_filename(filename(w))[3] & rank.keys())]
    if not fits:
        raise SystemExit(f"no usable wheel for {pkg['name']} {pkg['version']}")
    wheel = min(fits)[2]
    remote = Remote(url_of(wheel))
    with zipfile.ZipFile(io.BufferedReader(remote, 1 << 20)) as z:
        unpacked = sum(i.file_size for i, _ in aiparts.members(z))
    return {"name": pkg["name"], "version": pkg["version"], "file": filename(wheel),
            "url": url_of(wheel), "size": remote.size,
            "sha256": wheel["hashes"]["sha256"], "unpacked": unpacked}


def main():
    out = {"python": PYTHON, "targets": {}}
    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        locks = dict(zip(TARGETS, pool.map(lambda t: resolve(*t), TARGETS.values())))
        for target, pkgs in locks.items():
            order = wheel_tags(target)
            got = list(pool.map(lambda p: entry(p, order),
                                [p for p in pkgs if p["name"] not in FROM_APP]))
            got.sort(key=lambda p: -p["size"])
            out["targets"][target] = got
            print(f"{target}: {len(got)} packages, download "
                  f"{aiparts.human(aiparts.download_size(got))}, on disk "
                  f"{aiparts.human(aiparts.unpacked_size(got))}")
    with open(aiparts.MANIFEST, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, indent=1)
        f.write("\n")


if __name__ == "__main__":
    main()
