"""Upscaling: light-field super-resolution first, then optional AI upscaling.

Recommended chain (best detail per pixel for the F01's ~330 px lenslet grid):
    1. LF super-resolution 3x  (engine.render_hq) — real detail from the
       other views, no hallucination;
    2. for big prints, Swin2SR 4x (real-world: crisper edges and lettering, but it
       can invent texture; the faithful 2x added nothing worth having) — via Hugging Face transformers; weights download on first
       use; falls back to Lanczos if torch/transformers are missing. The 3x picture is
       shrunk a little first (SHRINK), for external AIs as well.
"""
from __future__ import annotations
import numpy as np
from PIL import Image

MODELS = {
    "Swin2SR 4x (real-world)": ("caidas/swin2SR-realworld-sr-x4-64-bsrgan-psnr", 4),
}
_cache = {}

# The 3x picture has more pixels than real detail, and some edges carry a faint beaded
# pattern from the lens grid. The AI takes that for detail and sharpens it, unless the
# picture is shrunk first. At 1/2, gravel and carpet smeared (by eye, on 6 photos).
SHRINK = 2 / 3


def available():
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
        return True
    except Exception:            # noqa: BLE001
        return False


def lanczos(img01, factor):
    im = Image.fromarray((np.clip(img01, 0, 1) * 255).astype(np.uint8))
    im = im.resize((im.width * factor, im.height * factor), Image.LANCZOS)
    return np.asarray(im).astype(np.float32) / 255


def resize(img01, width, height):
    chans = [Image.fromarray(img01[..., c].astype(np.float32)).resize((width, height), Image.LANCZOS)
             for c in range(img01.shape[-1])]
    return np.clip(np.stack([np.asarray(c) for c in chans], -1), 0, 1)


def enlarge(img01, times, ai):
    """A print `times` the size of a 3x picture. ai(picture, factor) does the enlarging, by
    about that factor; what it returns is resized to fit."""
    h, w = img01.shape[:2]
    small = resize(img01, max(round(w * SHRINK), 1), max(round(h * SHRINK), 1))
    return resize(ai(small, min(4, round(times / SHRINK))), w * times, h * times)


def ai_upscale(img01, model_name, tile=192, overlap=16, progress=None, prefer="auto"):
    """Tiled Swin2SR upscale of a float RGB image in [0,1] on the best device."""
    if model_name not in MODELS or not available():
        return lanczos(img01, MODELS.get(model_name, ("", 2))[1])
    from extralytro.device import get_device, run_with_fallback
    return run_with_fallback(lambda d: _ai_upscale(img01, model_name, tile, overlap,
                                                   progress, d), get_device(prefer))


def _ai_upscale(img01, model_name, tile, overlap, progress, device):
    import torch
    from transformers import Swin2SRForImageSuperResolution
    from extralytro.modelfiles import hub_model
    repo, f = MODELS[model_name]
    if repo not in _cache:
        folder, safe = hub_model(repo)
        m = Swin2SRForImageSuperResolution.from_pretrained(folder, use_safetensors=safe)
        m.eval()
        _cache[repo] = m
    model = _cache[repo].to(device)
    H, W = img01.shape[:2]
    out = np.zeros((H * f, W * f, 3), np.float32)
    wsum = np.zeros((H * f, W * f, 1), np.float32)
    step = tile - overlap
    ys = list(range(0, max(H - overlap, 1), step))
    xs = list(range(0, max(W - overlap, 1), step))
    total, n = len(ys) * len(xs), 0
    for y in ys:
        for x in xs:
            y1, x1 = min(y + tile, H), min(x + tile, W)
            y0, x0 = max(0, y1 - tile), max(0, x1 - tile)
            patch = img01[y0:y1, x0:x1]
            ph, pw = patch.shape[:2]
            # Swin2SR needs multiples of its window (8)
            py, px = (-ph) % 8, (-pw) % 8
            t = np.pad(patch, ((0, py), (0, px), (0, 0)), mode="reflect")
            with torch.no_grad():
                inp = torch.from_numpy(np.ascontiguousarray(t.transpose(2, 0, 1))).float()[None]
                res = model(pixel_values=inp.to(device)).reconstruction[0].cpu()
            res = res.clamp(0, 1).numpy().transpose(1, 2, 0)[:ph * f, :pw * f]
            wy = _ramp(ph * f, overlap * f)
            wx = _ramp(pw * f, overlap * f)
            w = (wy[:, None] * wx[None, :])[..., None]
            out[y0 * f:y1 * f, x0 * f:x1 * f] += res * w
            wsum[y0 * f:y1 * f, x0 * f:x1 * f] += w
            n += 1
            if progress:
                progress(n / total)
    return out / np.maximum(wsum, 1e-6)


def _ramp(n, o):
    r = np.ones(n, np.float32)
    if o > 0 and n > 2 * o:
        e = np.linspace(0.05, 1, o, dtype=np.float32)
        r[:o], r[-o:] = e, e[::-1]
    return r
