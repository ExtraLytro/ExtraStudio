"""Install ExtraStudio's dependencies with the right AI back-end for this PC.

Detects the hardware and picks a PyTorch build that will use it:
    NVIDIA GPU            -> CUDA build of torch (fastest on NVIDIA)
    NVIDIA RTX 50         -> a newer torch with CUDA 12.8 on Linux; DirectML on Windows,
                             unless you ask for CUDA with --cuda (untested on a real card)
    Windows, other GPU    -> torch + torch-directml (any DirectX 12 GPU: AMD, Intel,
                             and NVIDIA cards the CUDA build doesn't support)
    Apple silicon         -> standard torch (uses the GPU via MPS)
    anything else         -> CPU torch
At run time the app still auto-selects (and falls back to the CPU if a GPU op
fails), and Settings > AI processing device lets you override it.

    python tools/install_deps.py            # auto
    python tools/install_deps.py --cpu      # skip GPU back-ends
    python tools/install_deps.py --cuda     # RTX 50 on Windows: CUDA 12.8, not DirectML
    python tools/install_deps.py --no-ai    # core app only (no torch)
"""
import argparse
import os
import platform
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# shared with the packaged app, which downloads the same parts itself
from extralytro.aiparts import (CPU_INDEX, CUDA128_INDEX, CUDA_INDEX, TORCH,  # noqa: E402
                                TORCH_128, TRANSFORMERS, VISION, VISION_128,
                                available_targets, backend, detect)

CORE = ["PySide6", "numpy", "pillow", "tifffile", "imageio", "imageio-ffmpeg",
        "pyusb", "libusb-package"]


def pip(*args):
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", *args]
    print(">", " ".join(cmd), flush=True)
    subprocess.check_call(cmd)


def choose_backend(hw, cpu=False, cuda=False):
    """"cuda", "cuda128", "directml", "mps" or "cpu": the same choice the packaged app
    makes. cuda=True prefers a CUDA build wherever one supports the card."""
    if hw["system"] == "darwin":
        return "mps"
    backends = [backend(t) for t in available_targets(hw)]
    if cpu or not backends:
        return "cpu"
    if cuda:
        backends.sort(key=lambda b: not b.startswith("cuda"))
    return backends[0]


def installed_torch():
    from importlib import metadata
    try:
        return metadata.version("torch")
    except metadata.PackageNotFoundError:
        return None


def wrong_build(version, want):
    """True when the installed torch is for another CUDA version than we want, or for
    none. pip can see both as the same version and would keep it."""
    tag = {"cuda": "cu124", "cuda128": "cu128"}.get(want)
    local = (version or "").partition("+")[2]
    return bool(version) and (local if local.startswith("cu") else None) != tag


def main():
    ap = argparse.ArgumentParser()
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--cpu", action="store_true")
    how.add_argument("--cuda", action="store_true")
    how.add_argument("--no-ai", action="store_true")
    a = ap.parse_args()

    if sys.version_info[:2] != (3, 12):
        print(f"note: Python {sys.version.split()[0]} — GPU wheels (DirectML) need 3.12; "
              "falling back to CPU AI if they are unavailable.")
    pip("pip")
    pip(*CORE)
    if a.no_ai:
        print("Core app installed (AI features disabled).")
        return

    if sys.platform == "darwin" and platform.machine() != "arm64":
        print("Core app installed. AI features need an Apple-silicon Mac: "
              f"{TORCH} has no Intel-Mac build.")
        return

    hw = detect()
    print("GPUs found:", hw["gpus"] or ("NVIDIA" if hw["nvidia"] else "none reported"))
    want = choose_backend(hw, a.cpu, a.cuda)
    if a.cuda and not want.startswith("cuda"):
        print(f"No CUDA build fits this PC; using {want}.")
    elif hw["nvidia"] and not a.cpu and not want.startswith("cuda"):
        print(f"The CUDA build of {TORCH} doesn't support this NVIDIA card; using {want}.")
        if choose_backend(hw, cuda=True) == "cuda128":
            print("To try CUDA 12.8 on it instead (experimental), run setup with --cuda.")
    if want != "mps" and wrong_build(installed_torch(), want):
        print("Replacing the PyTorch build that doesn't match this PC.")
        subprocess.check_call([sys.executable, "-m", "pip", "uninstall", "-y",
                               "torch", "torchvision"])
    if want == "cuda128":
        # torch-directml only loads with torch 2.4.1
        subprocess.check_call([sys.executable, "-m", "pip", "uninstall", "-y",
                               "torch-directml"])
        print("NVIDIA RTX 50 -> CUDA 12.8 build")
        pip(TORCH_128, VISION_128, "--index-url", CUDA128_INDEX)
    elif want == "cuda":
        print("NVIDIA GPU -> CUDA build")
        pip(TORCH, VISION, "--index-url", CUDA_INDEX)
    elif want == "mps":
        pip(TORCH, VISION)
    else:
        pip(TORCH, VISION, "--index-url", CPU_INDEX)
        if want == "directml":
            try:
                pip("torch-directml")
            except subprocess.CalledProcessError:
                print("torch-directml unavailable for this Python; AI will run on the CPU.")
                want = "cpu"
    pip(TRANSFORMERS, "einops")

    # report what the app will use
    code = ("import sys; sys.path.insert(0, '.'); "
            "from extralytro.device import available_devices, describe, get_device; "
            "print('available:', available_devices()); print('auto ->', describe(get_device()))")
    subprocess.call([sys.executable, "-c", code])
    launcher = "run.bat" if sys.platform == "win32" else "./run.sh"
    print(f"\nDone ({want}). Start the app with {launcher}")


if __name__ == "__main__":
    main()
