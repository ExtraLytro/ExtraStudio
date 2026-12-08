"""Install ExtraLytro Studio's dependencies with the right AI back-end for this PC.

Detects the hardware and picks a PyTorch build that will use it:
    NVIDIA GPU            -> CUDA build of torch (fastest on NVIDIA)
    Windows, other GPU    -> torch + torch-directml (any DirectX 12 GPU: AMD, Intel,
                             and NVIDIA without CUDA)
    Apple silicon         -> standard torch (uses the GPU via MPS)
    anything else         -> CPU torch
At run time the app still auto-selects (and falls back to the CPU if a GPU op
fails), and Settings > AI processing device lets you override it.

    python tools/install_deps.py            # auto
    python tools/install_deps.py --cpu      # skip GPU back-ends
    python tools/install_deps.py --no-ai    # core app only (no torch)
"""
import argparse
import platform
import shutil
import subprocess
import sys

# torch-directml pins torch 2.4.x; keep every back-end on the same torch so the
# app code paths are identical, and pick transformers that supports it.
TORCH = "torch==2.4.1"
VISION = "torchvision==0.19.1"
TRANSFORMERS = "transformers>=4.45,<4.50"
CORE = ["PySide6", "numpy", "pillow", "tifffile", "imageio", "imageio-ffmpeg",
        "pyusb", "libusb-package"]


def pip(*args):
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", *args]
    print(">", " ".join(cmd), flush=True)
    subprocess.check_call(cmd)


def has_nvidia():
    if shutil.which("nvidia-smi"):
        try:
            return subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True,
                                  timeout=15).returncode == 0
        except Exception:            # noqa: BLE001
            return False
    return False


def gpu_names():
    if sys.platform != "win32":
        return []
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_VideoController | "
                              "Select-Object -ExpandProperty Name"],
                             capture_output=True, text=True, timeout=20).stdout
        return [l.strip() for l in out.splitlines() if l.strip()]
    except Exception:                # noqa: BLE001
        return []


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

    names = gpu_names()
    print("GPUs found:", names or "none reported")
    if not a.cpu and has_nvidia():
        print("NVIDIA GPU -> CUDA build")
        pip(TORCH, VISION, "--index-url", "https://download.pytorch.org/whl/cu124")
        backend = "cuda"
    elif sys.platform == "darwin":
        pip(TORCH, VISION)
        backend = "mps/cpu"
    else:
        pip(TORCH, VISION, "--index-url", "https://download.pytorch.org/whl/cpu")
        backend = "cpu"
        if not a.cpu and sys.platform == "win32" and names:
            try:
                pip("torch-directml")
                backend = "directml"
            except subprocess.CalledProcessError:
                print("torch-directml unavailable for this Python; AI will run on the CPU.")
    pip(TRANSFORMERS, "einops")

    # report what the app will use
    code = ("import sys; sys.path.insert(0, '.'); "
            "from extralytro.device import available_devices, describe, get_device; "
            "print('available:', available_devices()); print('auto ->', describe(get_device()))")
    subprocess.call([sys.executable, "-c", code])
    launcher = "run.bat" if sys.platform == "win32" else "./run.sh"
    print(f"\nDone ({backend}). Start the app with {launcher}")


if __name__ == "__main__":
    main()
