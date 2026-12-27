"""Monocular depth estimation (Depth Anything v2) for the fusion step.

The decoder gives sharp views but only a noisy, low-resolution light-field depth.
A monocular model gives a sharp, dense depth that is only relative (affine
ambiguous). `extralytro.depth.fuse_metric` rescales the mono depth onto the light
field's real geometry, so this module just needs to produce that mono depth.

torch/transformers are imported lazily inside the estimator, so importing this
module (or the stdlib-only parts of the package) never requires them. The model
weights download from the Hugging Face hub on first use.

    from extralytro.monodepth import DepthAnythingV2
    est = DepthAnythingV2()          # default: the Small checkpoint (CPU-friendly)
    mono = est.predict(rgb)          # (H, W) float32, larger = nearer

For tests and offline runs, `StubDepth` implements the same .predict() interface
without any model.
"""
from __future__ import annotations
import numpy as np

# Depth Anything v2 checkpoints on the HF hub (small is enough on CPU).
MODELS = {
    "small": "depth-anything/Depth-Anything-V2-Small-hf",
    "base": "depth-anything/Depth-Anything-V2-Base-hf",
    "large": "depth-anything/Depth-Anything-V2-Large-hf",
}


def _to_uint8_rgb(rgb: np.ndarray) -> np.ndarray:
    a = np.asarray(rgb)
    if a.ndim == 2:
        a = np.stack([a] * 3, axis=-1)
    if a.dtype.kind == "f":
        a = np.clip(a, 0, 1) * 255
    return a.astype(np.uint8)[:, :, :3]


class DepthAnythingV2:
    """Lazy Depth Anything v2 wrapper. Caches the loaded pipeline."""

    def __init__(self, size: str = "small", device: str | None = None):
        self.model_id = MODELS.get(size, size)
        self.device = device
        self._pipe = None

    def _load(self):
        if self._pipe is not None:
            return
        import torch
        from transformers import pipeline
        from .modelfiles import hub_model
        folder, safe = hub_model(self.model_id)
        dev = self.device or ("cuda" if torch.cuda.is_available() else "cpu")
        self._pipe = pipeline("depth-estimation", model=folder, device=dev,
                              model_kwargs={"use_safetensors": safe})

    def predict(self, rgb: np.ndarray) -> np.ndarray:
        """Return a dense (H, W) float32 depth for an RGB image (larger=nearer)."""
        from PIL import Image
        import torch
        import torch.nn.functional as F

        self._load()
        img = Image.fromarray(_to_uint8_rgb(rgb))
        H, W = img.height, img.width
        out = self._pipe(img)
        pd = out["predicted_depth"]
        if not torch.is_tensor(pd):
            pd = torch.as_tensor(np.asarray(pd))
        pd = pd.squeeze().float()
        pd = F.interpolate(pd[None, None], size=(H, W),
                           mode="bicubic", align_corners=False)[0, 0]
        return pd.detach().cpu().numpy().astype(np.float32)


class StubDepth:
    """A deterministic fake estimator for tests/offline use.

    Without `truth` it returns a smooth diagonal ramp. With `truth` it returns an
    affine-scrambled, lightly-noised version of it, so a fuse_metric round trip
    can be checked without downloading a model.
    """

    def __init__(self, truth: np.ndarray | None = None, a=0.4, b=-0.7, noise=0.0,
                 seed=0):
        self.truth = truth
        self.a, self.b, self.noise = a, b, noise
        self.rng = np.random.default_rng(seed)

    def predict(self, rgb: np.ndarray) -> np.ndarray:
        if self.truth is not None:
            out = self.a * self.truth + self.b
            if self.noise:
                out = out + self.rng.normal(0, self.noise, out.shape)
            return out.astype(np.float32)
        a = np.asarray(rgb)
        H, W = a.shape[:2]
        yy, xx = np.mgrid[0:H, 0:W]
        return ((yy + xx) / (H + W)).astype(np.float32)


def estimate(rgb: np.ndarray, size: str = "small") -> np.ndarray:
    """One-shot convenience: load Depth Anything v2 and predict."""
    return DepthAnythingV2(size=size).predict(rgb)
