"""Pick a torch device on whatever hardware is present, out of the box.

'auto' priority:
    CUDA      NVIDIA (CUDA torch build)
    DirectML  any DirectX 12 GPU on Windows — AMD, NVIDIA or Intel (torch-directml)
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

CHOICES = ("auto", "cuda", "directml", "mps", "cpu")


def _directml():
    try:
        import torch_directml
        if torch_directml.is_available():
            return torch_directml
    except Exception:            # noqa: BLE001
        pass
    return None


def get_device(prefer: str = "auto"):
    import torch
    prefer = (prefer or "auto").lower()

    if prefer in ("auto", "cuda") and torch.cuda.is_available():
        return torch.device("cuda")
    if prefer == "cuda":
        raise RuntimeError("CUDA requested but not available (need a CUDA torch "
                           "build + NVIDIA GPU)")

    if prefer in ("auto", "directml"):
        dml = _directml()
        if dml is not None:
            return dml.device()
        if prefer == "directml":
            raise RuntimeError("DirectML requested but torch-directml is not "
                               "installed/available (pip install torch-directml)")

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
            cap = torch.cuda.get_device_capability(i)
            return f"CUDA: {name} (sm_{cap[0]}{cap[1]})"
        except Exception:        # noqa: BLE001
            return "CUDA device"
    if "privateuse" in t or "dml" in t:            # DirectML shows as privateuseone
        dml = _directml()
        try:
            return f"DirectML: {dml.device_name(0).split(chr(0))[0].strip()}" if dml else "DirectML"
        except Exception:        # noqa: BLE001
            return "DirectML"
    if t == "mps":
        return "Apple GPU (MPS)"
    return f"CPU ({os.cpu_count()} threads)"


def available_devices():
    """[(key, description)] of every back-end usable on this machine."""
    out = [("auto", "Automatic (best available)")]
    try:
        import torch
    except Exception:            # noqa: BLE001
        return out + [("cpu", "CPU (AI features need torch)")]
    if torch.cuda.is_available():
        out.append(("cuda", describe(torch.device("cuda"))))
    dml = _directml()
    if dml is not None:
        out.append(("directml", describe(dml.device())))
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
