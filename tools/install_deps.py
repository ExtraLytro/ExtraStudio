"""Install ExtraStudio's dependencies with the right AI back-end for this PC.

Detects the hardware and picks a PyTorch build that will use it:
    NVIDIA GPU            -> CUDA build of torch (fastest on NVIDIA), if this torch
                             supports the card; RTX 50 cards are too new for it
    Windows, other GPU    -> torch + torch-directml (any DirectX 12 GPU: AMD, Intel,
                             and NVIDIA cards the CUDA build doesn't support)
    Apple silicon         -> standard torch (uses the GPU via MPS)
    anything else         -> CPU torch
At run time the app still auto-selects (and falls back to the CPU if a GPU op
fails), and Settings > AI processing device lets you override it.

    python tools/install_deps.py            # auto
    python tools/install_deps.py --cpu      # skip GPU back-ends
    python tools/install_deps.py --no-ai    # core app only (no torch)
"""
import argparse
import os
import platform
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# shared with the packaged app, which downloads the same parts itself
from extralytro.aiparts import (CPU_INDEX, CUDA_INDEX, TORCH, TRANSFORMERS,  # noqa: E402
                                VISION, available_targets, backend, detect)

CORE = ["PySide6", "numpy", "pillow", "tifffile", "imageio", "imageio-ffmpeg",
        "pyusb", "libusb-package"]


def pip(*args):
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", *args]
    print(">", " ".join(cmd), flush=True)
    subprocess.check_call(cmd)


def choose_backend(hw, cpu=False):
    """"cuda", "directml", "mps" or "cpu": the same choice the packaged app makes."""
    if hw["system"] == "darwin":
        return "mps"
    targets = available_targets(hw)
    return "cpu" if cpu or not targets else backend(targets[0])


def installed_torch():
    from importlib import metadata
    try:
        return metadata.version("torch")
    except metadata.PackageNotFoundError:
        return None


def wrong_build(version, want):
    """True when the installed torch is the CUDA build and we want another, or the
    other way round. pip sees both as the same version and would keep it."""
    return bool(version) and ("+cu" in version) != (want == "cuda")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--no-ai", action="store_true")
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
    want = choose_backend(hw, a.cpu)
    if hw["nvidia"] and not a.cpu and want != "cuda":
        print(f"The CUDA build of {TORCH} doesn't support this NVIDIA card; using {want}.")
    if want != "mps" and wrong_build(installed_torch(), want):
        print("Replacing the PyTorch build that doesn't match this PC.")
        subprocess.check_call([sys.executable, "-m", "pip", "uninstall", "-y",
                               "torch", "torchvision"])
    if want == "cuda":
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
