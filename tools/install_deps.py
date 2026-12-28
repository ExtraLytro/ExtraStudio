"""Install ExtraStudio's dependencies with the right AI back-end for this PC.

Detects the hardware and picks a PyTorch build that will use it:
    NVIDIA GPU            -> CUDA build of torch (an older one for cards before the
                             GTX 16 / RTX 20, or for a driver older than 580)
    AMD Radeon RX 5000 on -> AMD's own ROCm build, also for recent Ryzen graphics
    Intel Arc             -> XPU build, also for the Arc graphics in a Core Ultra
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
from extralytro.aiparts import (CPU_INDEX, CUDA126_INDEX, CUDA_INDEX, ROCM,  # noqa: E402
                                ROCM_INDEX, TORCH, TORCH_126, TRANSFORMERS, VISION,
                                VISION_126, XPU_INDEX, available_targets, backend, detect)

CORE = ["PySide6", "numpy", "pillow", "tifffile", "imageio", "imageio-ffmpeg",
        "pyusb", "libusb-package"]


def pip(*args):
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", *args]
    print(">", " ".join(cmd), flush=True)
    subprocess.check_call(cmd)


def choose_backend(hw, cpu=False):
    """"cuda", "cuda126", "rocm", "xpu", "mps" or "cpu"."""
    if hw["system"] == "darwin":
        return "mps"
    targets = available_targets(hw)
    return backend(targets[0]) if targets and not cpu else "cpu"


def torch_args(want, hw):
    """What to give pip for torch and torchvision."""
    if want == "rocm":
        return [f"{name}[device-{hw['amd']}]=={pin.split('==')[1]}+rocm{ROCM}"
                for name, pin in (("torch", TORCH), ("torchvision", VISION))] + [
                    "--index-url", ROCM_INDEX]
    if want == "cuda126":
        return [TORCH_126, VISION_126, "--index-url", CUDA126_INDEX]
    index = {"cuda": CUDA_INDEX, "xpu": XPU_INDEX, "cpu": CPU_INDEX}.get(want)
    return [TORCH, VISION, *(["--index-url", index] if index else [])]


def installed_torch():
    from importlib import metadata
    try:
        return metadata.version("torch")
    except metadata.PackageNotFoundError:
        return None


def wrong_build(version, want):
    """True when the installed torch is for other hardware than we want. pip can see both
    as the same version and would keep it."""
    tag = {"cuda": CUDA_INDEX.rsplit("/", 1)[1], "cuda126": CUDA126_INDEX.rsplit("/", 1)[1],
           "rocm": f"rocm{ROCM}", "xpu": "xpu"}.get(want, "")
    local = (version or "").partition("+")[2]
    return bool(version) and (local if local != "cpu" else "") != tag


def qt_loads():
    return subprocess.run([sys.executable, "-c", "import PySide6.QtCore"],
                          capture_output=True).returncode == 0


def repair_qt():
    """Updating PySide6 6.12.0 in place deletes files its packages share, and the app
    then can't start. pip doesn't notice, so check, and install Qt afresh."""
    if qt_loads():
        return
    print("Qt doesn't load after the update; installing it again.")
    subprocess.check_call([sys.executable, "-m", "pip", "uninstall", "-y", "PySide6",
                           "PySide6_Addons", "PySide6_Essentials", "PySide6_Pdf",
                           "PySide6_WebEngine", "shiboken6"])
    pip("PySide6")
    if not qt_loads():
        sys.exit("Qt still doesn't load, so ExtraStudio can't start. Delete the .venv "
                 "folder and run setup again.")


def main():
    ap = argparse.ArgumentParser()
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--cpu", action="store_true")
    how.add_argument("--no-ai", action="store_true")
    a = ap.parse_args()

    if sys.version_info[:2] != (3, 12):
        print(f"note: ExtraStudio is tested with Python 3.12, and this is "
              f"{sys.version.split()[0]}. The AI packages may not exist for it.")
    pip("pip")
    pip(*CORE)
    repair_qt()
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
    print("PyTorch build:", want, hw["amd"] if want == "rocm" else "")
    if want == "cuda126" and (hw["cuda_cap"] or 0) >= 7.5:
        print("A newer NVIDIA driver (580 or later) would allow the current CUDA build; "
              "run setup again after updating it.")
    elif want == "cpu" and not a.cpu and any("radeon" in g.lower() for g in hw["gpus"]):
        print("AMD's PyTorch doesn't run on this Radeon, or AMD's own driver isn't "
              "installed (the one from Windows Update may lack a part). AI will use the CPU.")
    # earlier versions used torch-directml, which only loads with the old torch 2.4.1
    old = ["torch-directml"]
    if want != "mps" and wrong_build(installed_torch(), want):
        print("Replacing the PyTorch build that doesn't match this PC.")
        old += ["torch", "torchvision"]
    subprocess.check_call([sys.executable, "-m", "pip", "uninstall", "-y", *old])
    pip(*torch_args(want, hw))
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
