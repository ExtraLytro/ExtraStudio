"""Pick a torch device on whatever hardware is present, out of the box.

'auto' priority:
    CUDA      NVIDIA (CUDA torch build), or AMD (ROCm build: torch calls it "cuda" too)
    XPU       Intel Arc graphics (XPU torch build)
    MPS       Apple silicon GPU
    CPU       always works

Lazy torch import so the rest of the package stays torch-free. GPU back-ends
don't support every op, so `run_with_fallback` retries a job on the CPU if the
GPU raises — the user always gets a result.

    from extralytro.device import get_device, describe, run_with_fallback
    dev = get_device()                      # auto
    out = run_with_fallback(lambda d: model_on(d), dev)
"""
from __future__ import annotations
import logging

log = logging.getLogger("extralytro")

CHOICES = ("auto", "cuda", "xpu", "mps", "cpu")


def _best_cuda():
    """The graphics card, not the graphics built into the processor, when a PC has both."""
    import torch
    if getattr(torch.version, "hip", None):
        # AMD's convolution library (MIOpen, which torch switches with this flag) makes
        # DistgSSR 17 times slower on an RX 9070 XT than torch's own convolutions
        torch.backends.cudnn.enabled = False
    n = torch.cuda.device_count()
    if n < 2:
        return torch.device("cuda")

    def rank(i):
        p = torch.cuda.get_device_properties(i)
        return not getattr(p, "is_integrated", False), p.total_memory
    return torch.device("cuda", max(range(n), key=rank))


def _xpu_available():
    import torch
    xpu = getattr(torch, "xpu", None)
    return xpu is not None and xpu.is_available()


def get_device(prefer: str = "auto"):
    import torch
    prefer = (prefer or "auto").lower()
    if prefer not in CHOICES:            # "directml", saved by an earlier version
        prefer = "auto"

    if prefer in ("auto", "cuda") and torch.cuda.is_available():
        return _best_cuda()
    if prefer == "cuda":
        raise RuntimeError("CUDA requested but not available (need an NVIDIA GPU with a "
                           "CUDA torch build, or an AMD GPU with a ROCm one)")

    if prefer in ("auto", "xpu"):
        if _xpu_available():
            return torch.device("xpu")
        if prefer == "xpu":
            raise RuntimeError("XPU requested but not available (need Intel Arc graphics "
                               "and an XPU torch build)")

    if prefer in ("auto", "mps"):
        mps = getattr(torch.backends, "mps", None)
        if mps is not None and mps.is_available():
            return torch.device("mps")
        if prefer == "mps":
            raise RuntimeError("MPS requested but not available (Apple silicon only)")

    return torch.device("cpu")


def is_cpu(device) -> bool:
    return str(getattr(device, "type", device)) == "cpu"


def describe(device=None) -> str:
    """Human-readable line about the selected device (for logging / the UI)."""
    import os
    import torch
    if device is None:
        device = get_device()
    t = str(getattr(device, "type", device))
    if t == "cuda":
        try:
            i = device.index or 0
            name = torch.cuda.get_device_name(i)
            if getattr(torch.version, "hip", None):
                return f"ROCm: {name}"
            cap = torch.cuda.get_device_capability(i)
            return f"CUDA: {name} (sm_{cap[0]}{cap[1]})"
        except Exception:        # noqa: BLE001
            return "CUDA device"
    if t == "xpu":
        try:
            return f"XPU: {torch.xpu.get_device_name(device.index or 0)}"
        except Exception:        # noqa: BLE001
            return "Intel GPU (XPU)"
    if t == "mps":
        return "Apple GPU (MPS)"
    return f"CPU ({os.cpu_count()} threads)"


def available_devices():
    """[(key, description)] of every back-end usable on this machine."""
    out = [("auto", "Automatic (best available)")]
    try:
        import torch
    except Exception:            # noqa: BLE001
        return out + [("cpu", "CPU (built-in AI not installed)")]
    if torch.cuda.is_available():
        out.append(("cuda", describe(_best_cuda())))
    if _xpu_available():
        out.append(("xpu", describe(torch.device("xpu"))))
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        out.append(("mps", "Apple GPU (MPS)"))
    out.append(("cpu", describe(torch.device("cpu"))))
    return out


def run_with_fallback(job, device):
    """Run job(device); if a GPU back-end fails, log it and rerun on the CPU."""
    try:
        return job(device)
    except Exception as e:       # noqa: BLE001
        if is_cpu(device):
            raise
        import torch
        log.warning("GPU job failed on %s (%s); retrying on CPU", describe(device), e)
        return job(torch.device("cpu"))
