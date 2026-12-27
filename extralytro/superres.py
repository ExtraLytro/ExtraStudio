"""Learned light-field spatial super-resolution (x2) via BasicLFSR's DistgSSR.

Upscales each sub-aperture view ~2x while keeping angular consistency, so refocus
and depth still work on the result. DistgSSR is pure 2D-conv (DirectML-friendly)
and trained at 5x5, so we feed the central 5x5 of our light field. Y channel is
super-resolved by the net; Cb/Cr are bicubic-upscaled and rejoined — the model's
own pipeline, which keeps colour angularly consistent.

    from extralytro import superres
    Lsr = superres.super_resolve_lf(L, scale=2)      # L[U,V,H,W,3] -> [5,5,2H,2W,3]

Runs on CUDA (NVIDIA Pascal servers) / DirectML (Radeon 9070XT on Windows) / CPU
via extralytro.device. Needs: torch, einops, and the DistgSSR model + weights
(vendored in extralytro/third_party; weights in ~/.extralytro/models, fetched
from the BasicLFSR release on first use). Denoise the light field
first — these weights are bicubic-degradation-trained and amplify sensor noise.
"""
from __future__ import annotations
import os
import sys

import numpy as np

from . import modelfiles

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BASICLFSR = os.path.join(_ROOT, "vendor", "BasicLFSR")
_MODELS = os.path.join(_ROOT, "models")
ANGRES = 5


USER_MODELS = os.path.join(os.path.expanduser("~"), ".extralytro", "models")
WEIGHTS_URL = ("https://github.com/ZhengyuLiang24/BasicLFSR/releases/download/v1.0/"
               "DistgSSR_{scale}xSR_5x5.pth.tar")


def _find_weights(scale):
    """The DistgSSR weights already on this PC (user model dir, then repo models/), or
    None. Files that don't match the known checksum are ignored."""
    name = f"DistgSSR_{scale}xSR_5x5.pth.tar"
    for d in (USER_MODELS, _MODELS):
        p = os.path.join(d, name)
        if modelfiles.matches(p, modelfiles.DISTGSSR[name]):
            return p
    return None


def _weights_path(scale):
    """Checked DistgSSR weights, downloaded if they aren't here yet."""
    found = _find_weights(scale)
    if found:
        return found
    import urllib.request
    name = f"DistgSSR_{scale}xSR_5x5.pth.tar"
    os.makedirs(USER_MODELS, exist_ok=True)
    dst = os.path.join(USER_MODELS, name)
    urllib.request.urlretrieve(WEIGHTS_URL.format(scale=scale), dst + ".part")
    if not modelfiles.matches(dst + ".part", modelfiles.DISTGSSR[name]):
        os.remove(dst + ".part")
        raise modelfiles.ModelFileError(name)
    os.replace(dst + ".part", dst)
    return dst


def weights_available(scale=2):
    return _find_weights(scale) is not None


def available():
    """True when torch + einops are installed (weights download on first use)."""
    try:
        import torch  # noqa: F401
        import einops  # noqa: F401
        return True
    except Exception:          # noqa: BLE001
        return False

_net_cache = {}


class _Args:
    def __init__(self, scale):
        self.angRes_in = ANGRES
        self.angRes_out = ANGRES
        self.scale_factor = scale


def _rgb2ycbcr(x):
    y = np.zeros_like(x, dtype=np.float64)
    y[..., 0] = 65.481 * x[..., 0] + 128.553 * x[..., 1] + 24.966 * x[..., 2] + 16.0
    y[..., 1] = -37.797 * x[..., 0] - 74.203 * x[..., 1] + 112.000 * x[..., 2] + 128.0
    y[..., 2] = 112.000 * x[..., 0] - 93.786 * x[..., 1] - 18.214 * x[..., 2] + 128.0
    return y / 255.0


def _ycbcr2rgb(x):
    mat = np.array([[65.481, 128.553, 24.966],
                    [-37.797, -74.203, 112.0],
                    [112.0, -93.786, -18.214]])
    inv = np.linalg.inv(mat)
    offset = inv @ np.array([16, 128, 128])
    inv = inv * 255
    y = np.empty_like(x, dtype=np.float64)
    for i in range(3):
        y[..., i] = (inv[i, 0] * x[..., 0] + inv[i, 1] * x[..., 1]
                     + inv[i, 2] * x[..., 2] - offset[i])
    return np.clip(y, 0, 1)


def _image_extend(Im, bdr):
    import torch
    _, _, h, w = Im.size()
    ud = torch.flip(Im, dims=[-2])
    lr = torch.flip(Im, dims=[-1])
    diag = torch.flip(Im, dims=[-1, -2])
    up = torch.cat((diag, ud, diag), dim=-1)
    mid = torch.cat((lr, Im, lr), dim=-1)
    ext = torch.cat((up, mid, up), dim=-2)
    return ext[:, :, h - bdr[0]:2 * h + bdr[1], w - bdr[2]:2 * w + bdr[3]]


def _lf_divide(data, angRes, patch, stride):
    """Inlined from BasicLFSR utils (torch+einops only, no skimage)."""
    import torch.nn.functional as F
    from einops import rearrange
    data = rearrange(data, "(a1 h) (a2 w) -> (a1 a2) 1 h w", a1=angRes, a2=angRes)
    _, _, h0, w0 = data.size()
    bdr = (patch - stride) // 2
    numU = (h0 + bdr * 2 - 1) // stride
    numV = (w0 + bdr * 2 - 1) // stride
    data_pad = _image_extend(data, [bdr, bdr + stride - 1, bdr, bdr + stride - 1])
    sub = F.unfold(data_pad, kernel_size=patch, stride=stride)
    sub = rearrange(sub, "(a1 a2) (h w) (n1 n2) -> n1 n2 (a1 h) (a2 w)",
                    a1=angRes, a2=angRes, h=patch, w=patch, n1=numU, n2=numV)
    return sub, numU, numV


def _lf_integrate(subLF, angRes, pz, stride, h, w):
    from einops import rearrange
    if subLF.dim() == 4:
        subLF = rearrange(subLF, "n1 n2 (a1 h) (a2 w) -> n1 n2 a1 a2 h w",
                          a1=angRes, a2=angRes)
    bdr = (pz - stride) // 2
    out = subLF[:, :, :, :, bdr:bdr + stride, bdr:bdr + stride]
    out = rearrange(out, "n1 n2 a1 a2 h w -> a1 a2 (n1 h) (n2 w)")
    return out[:, :, 0:h, 0:w]


def _load_net(scale, device):
    key = (scale, str(device))
    if key in _net_cache:
        return _net_cache[key]
    import torch
    try:                                   # vendored copy (ExtraLytro Studio)
        from .third_party import distgssr as mod
    except ImportError:                    # research checkout with vendor/BasicLFSR
        if _BASICLFSR not in sys.path:
            sys.path.insert(0, _BASICLFSR)
        import importlib
        mod = importlib.import_module("model.SR.DistgSSR")
    net = mod.get_model(_Args(scale))
    ckpt = torch.load(_weights_path(scale), map_location="cpu", weights_only=True)
    state = ckpt.get("state_dict", ckpt)
    state = {k.replace("module.", ""): v for k, v in state.items()}
    net.load_state_dict(state)
    net.eval().to(device)
    _net_cache[key] = net
    return net


def _central_5x5(L):
    U, V = L.shape[0], L.shape[1]
    if U < ANGRES or V < ANGRES:
        raise ValueError(f"need >= {ANGRES}x{ANGRES} views, got {U}x{V}")
    u0 = (U - ANGRES) // 2
    v0 = (V - ANGRES) // 2
    return L[u0:u0 + ANGRES, v0:v0 + ANGRES]


def super_resolve_lf(L, scale=2, device=None, patch=32, stride=16, prefer="auto",
                     denoise=True, progress=None):
    """Super-resolve a light field x`scale`. Returns L[5,5, H*scale, W*scale, 3].

    `denoise` chroma-denoises each view first — the weights are trained on clean
    bicubic downsampling and otherwise amplify the sensor's colour speckle.
    """
    import torch
    from einops import rearrange
    from .device import get_device
    from . import color as _color

    if device is None:
        device = get_device(prefer)
    net = _load_net(scale, device)

    L5 = _central_5x5(np.asarray(L, dtype=np.float64))
    if denoise:
        L5 = np.stack([[_color.denoise_chroma(L5[u, v], k=5)
                        for v in range(L5.shape[1])] for u in range(L5.shape[0])])
    H, W = L5.shape[2], L5.shape[3]

    # per-view YCbCr; SR the Y SAI tile, bicubic the chroma
    ycc = np.stack([[_rgb2ycbcr(L5[u, v]) for v in range(ANGRES)]
                    for u in range(ANGRES)])        # (5,5,H,W,3)
    y_sai = np.zeros((ANGRES * H, ANGRES * W), np.float64)
    for u in range(ANGRES):
        for v in range(ANGRES):
            y_sai[u * H:(u + 1) * H, v * W:(v + 1) * W] = ycc[u, v, :, :, 0]

    data = torch.from_numpy(y_sai).float()
    sub, n1, n2 = _lf_divide(data, ANGRES, patch, stride)   # n1 n2 (a1 ph) (a2 pw)
    sub = rearrange(sub, "n1 n2 a1h a2w -> (n1 n2) 1 a1h a2w").to(device)

    outs = []
    with torch.no_grad():
        for i in range(sub.shape[0]):               # minibatch 1: bounded memory
            outs.append(net(sub[i:i + 1], [ANGRES, ANGRES]).cpu())
            if progress:
                progress((i + 1) / sub.shape[0])
    out = torch.cat(outs, 0)
    out = rearrange(out, "(n1 n2) 1 a1h a2w -> n1 n2 a1h a2w", n1=n1, n2=n2)
    y_sr = _lf_integrate(out, ANGRES, patch * scale, stride * scale,
                         H * scale, W * scale)       # a1 a2 (H*s) (W*s)
    y_sr = y_sr.numpy()

    # assemble output views: SR Y + bicubic Cb/Cr -> RGB
    from PIL import Image
    Lout = np.zeros((ANGRES, ANGRES, H * scale, W * scale, 3), np.float32)
    def up_chan(ch):
        im = Image.fromarray((np.clip(ch, 0, 1) * 255).astype(np.uint8), mode="L")
        return np.asarray(im.resize((W * scale, H * scale), Image.BICUBIC),
                          np.float64) / 255.0

    for u in range(ANGRES):
        for v in range(ANGRES):
            cb = up_chan(ycc[u, v, :, :, 1])
            cr = up_chan(ycc[u, v, :, :, 2])
            merged = np.dstack([np.clip(y_sr[u, v], 0, 1), cb, cr])
            Lout[u, v] = _ycbcr2rgb(merged).astype(np.float32)
    return Lout
