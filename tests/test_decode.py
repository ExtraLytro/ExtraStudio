"""Offline decode tests using a synthetic light field (needs numpy).

Strategy: build known sub-aperture views, paint them into a lenslet image on a
rectangular integer grid, and confirm the decoder recovers the views exactly.
Also round-trip the 12-bit packer and sanity-check demosaic and refocus.

    .venv/Scripts/python -m pytest tests/test_decode.py -q
    .venv/Scripts/python tests/test_decode.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from extralytro import rawfmt
from extralytro import decode
from extralytro import color
from extralytro.decode import GridSpec


class _CC:
    black = 168.0
    white = 4095.0
    wb = (1.0, 1.04, 1.33)
    ccm = [1.5, -0.4, -0.1, -0.2, 1.3, -0.1, 0.0, -0.3, 1.3]
    gamma = 0.4167


def test_color_linearize_black_white():
    bayer = np.array([[168, 4095], [2131, 168]], dtype=np.float32)
    lin = color.linearize(bayer, _CC)
    assert abs(lin[0, 0]) < 1e-6 and abs(lin[0, 1] - 1.0) < 1e-6
    assert abs(lin[1, 0] - 0.5) < 0.01


def test_dark_parts_are_not_brightened_by_noise():
    """Noise below black counts as much as noise above it: averages stay true."""
    rng = np.random.default_rng(0)
    true = 5.0                                                   # levels above black, noise 18
    bayer = np.round(168 + true + rng.normal(0, 18, (400, 400)))
    rgb = decode.demosaic(color.linearize(bayer, _CC), "bggr", normalize=False) * (4095 - 168)
    assert np.abs(rgb.mean((0, 1)) - true).max() < 0.4, rgb.mean((0, 1))


def test_color_denoise_chroma_preserves_luma():
    rng = np.random.default_rng(5)
    img = np.clip(0.5 + rng.normal(0, 0.05, (24, 24, 3)), 0, 1).astype(np.float32)
    out = color.denoise_chroma(img, k=5)
    assert out.shape == img.shape
    # mean luma preserved; chroma variance reduced
    lw = np.array([0.2126, 0.7152, 0.0722])
    assert abs(float((out @ lw).mean()) - float((img @ lw).mean())) < 0.02
    ci = img - (img @ lw)[..., None]
    co = out - (out @ lw)[..., None]
    assert co.var() < ci.var()


def test_unsharp_mask_increases_edge_contrast():
    img = np.zeros((20, 20, 3), np.float32)
    img[:, 10:] = 0.6                             # a soft edge
    img = color._boxblur3(img.astype(np.float64), 3).astype(np.float32)
    sharp = color.unsharp_mask(img, amount=1.5, radius=3)
    # gradient across the edge is stronger after sharpening
    g0 = np.abs(np.diff(img[10, :, 0])).max()
    g1 = np.abs(np.diff(sharp[10, :, 0])).max()
    assert g1 > g0


def test_match_reference_matches_channel_means():
    rng = np.random.default_rng(6)
    src = np.clip(rng.normal(0.4, 0.1, (16, 16, 3)), 0, 1)
    ref = np.clip(rng.normal(0.6, 0.2, (16, 16, 3)), 0, 1)
    out = color.match_reference(src, ref)
    for ch in range(3):
        assert abs(out[..., ch].mean() - ref[..., ch].mean()) < 0.05


def test_color_develop_range_and_wb():
    rgb = np.full((8, 8, 3), 0.3, np.float32)
    out = color.develop(rgb, _CC, exposure=1.0)
    assert out.shape == (8, 8, 3)
    assert 0.0 <= float(out.min()) and float(out.max()) <= 1.0
    # auto-exposure path also stays in range
    out2 = color.develop(rgb, _CC)
    assert 0.0 <= float(out2.min()) and float(out2.max()) <= 1.0


def test_pack_unpack_roundtrip():
    rng = np.random.default_rng(0)
    px = rng.integers(0, 4096, size=4000, dtype=np.uint16)
    for order in ("msb", "lsb"):
        back = rawfmt.unpack12(rawfmt.pack12(px, order=order), order=order)
        assert np.array_equal(px, back[: px.size]), order


def _build_lenslet(L, grid):
    """Inverse of extract_subapertures for an integer-pitch rectangular grid."""
    S = grid.samples
    c = S // 2
    H = int(grid.oy + grid.ny * grid.pitch) + S
    W = int(grid.ox + grid.nx * grid.pitch) + S
    img = np.zeros((H, W), dtype=np.float32)
    iy = (grid.oy + np.arange(grid.ny) * grid.pitch).astype(int)
    ix = (grid.ox + np.arange(grid.nx) * grid.pitch).astype(int)
    for a in range(S):
        for b in range(S):
            yy = iy + (a - c)
            xx = ix + (b - c)
            img[np.ix_(yy, xx)] = L[a, b]
    return img


def test_subaperture_recovery_exact():
    S, ny, nx = 7, 12, 16
    pitch = 10
    rng = np.random.default_rng(1)
    L_true = rng.random((S, S, ny, nx), dtype=np.float32)
    grid = GridSpec(pitch=pitch, oy=20, ox=20, ny=ny, nx=nx, samples=S)
    lenslet = _build_lenslet(L_true, grid)
    L = decode.extract_subapertures(lenslet, grid)
    assert L.shape == (S, S, ny, nx)
    assert np.allclose(L, L_true), "views not recovered exactly"


def test_refocus_zero_is_mean():
    S, ny, nx = 5, 8, 8
    rng = np.random.default_rng(2)
    L = rng.random((S, S, ny, nx), dtype=np.float32)
    r0 = decode.refocus(L, 0.0)
    assert np.allclose(r0, L.reshape(S * S, ny, nx).mean(0), atol=1e-5)


def test_refocus_sharpens_matching_disparity():
    # A single bright point that sits at a disparity matching slope=+1 across
    # views should refocus to a sharper (higher-peak) spot at that slope.
    S, ny, nx = 7, 40, 40
    c = S // 2
    L = np.zeros((S, S, ny, nx), dtype=np.float32)
    py, px = 20, 20
    for a in range(S):
        for b in range(S):
            yy = py + (a - c)
            xx = px + (b - c)
            if 0 <= yy < ny and 0 <= xx < nx:
                L[a, b, yy, xx] = 1.0
    # the matching slope has one sign under this shift convention; check the
    # best of +/-1 sharpens strongly vs slope 0 (which smears the moving point)
    peak_match = max(decode.refocus(L, -1.0).max(), decode.refocus(L, 1.0).max())
    peak_zero = decode.refocus(L, 0.0).max()
    assert peak_match > peak_zero * 10, (peak_match, peak_zero)


def test_microlens_centers_hex_offset():
    grid = GridSpec(pitch=12, oy=10, ox=10, ny=4, nx=4, samples=5,
                    hexgrid=True, row_pitch=10)
    cy, cx = decode.microlens_centers(grid)
    # even rows start at ox; odd rows are shifted by pitch/2
    assert cx[0, 0] == 10 and cx[1, 0] == 16            # 10 + 12/2
    assert cy[1, 0] == 20 and cy[0, 0] == 10            # row_pitch = 10


def _build_hex_lenslet(L, grid):
    """Splat views onto a lenslet image at integer hex centres (exact case)."""
    S = grid.samples
    c = S // 2
    cy, cx = decode.microlens_centers(grid)
    cy = np.rint(cy).astype(int)
    cx = np.rint(cx).astype(int)
    H = int(cy.max()) + S + 2
    W = int(cx.max()) + S + 2
    img = np.zeros((H, W), np.float32)
    for a in range(S):
        for b in range(S):
            img[cy + (a - c), cx + (b - c)] = L[a, b]
    return img


def test_hex_subaperture_recovery_exact():
    # even integer pitch + integer row pitch + no rotation -> integer centres,
    # so bilinear sampling is exact and the hex offset logic is verified.
    S, ny, nx = 5, 10, 12
    grid = GridSpec(pitch=12, oy=20, ox=20, ny=ny, nx=nx, samples=S,
                    hexgrid=True, row_pitch=12)
    rng = np.random.default_rng(5)
    L_true = rng.random((S, S, ny, nx), dtype=np.float32)
    lenslet = _build_hex_lenslet(L_true, grid)
    L = decode.extract_subapertures(lenslet, grid)
    assert np.allclose(L, L_true, atol=1e-5), "hex views not recovered"


def test_subpixel_pitch_runs_and_is_finite():
    # non-integer pitch + small rotation: exercises bilinear; just check it is
    # finite and roughly matches a bright marker's location.
    S, ny, nx = 5, 8, 8
    grid = GridSpec(pitch=9.5, oy=15.3, ox=15.3, ny=ny, nx=nx, samples=S,
                    rotation=0.01)
    img = np.zeros((200, 200), np.float32)
    img[::3, ::3] = 1.0
    L = decode.extract_subapertures(img, grid)
    assert np.isfinite(L).all()
    assert L.shape == (S, S, ny, nx)


def test_demosaic_shape_and_range():
    bayer = (np.random.default_rng(3).random((32, 32)) * 4095).astype(np.uint16)
    rgb = decode.demosaic_grbg(bayer)
    assert rgb.shape == (32, 32, 3)
    assert 0.0 <= float(rgb.min()) and float(rgb.max()) <= 1.0


def test_demosaic_bggr_channel_placement():
    # a constant-per-channel BGGR tile must land each colour in the right plane
    bayer = np.zeros((4, 4), np.float32)
    bayer[0::2, 0::2] = 10   # B at (0,0)
    bayer[0::2, 1::2] = 20   # G
    bayer[1::2, 0::2] = 20   # G
    bayer[1::2, 1::2] = 30   # R
    rgb = decode.demosaic(bayer, "bggr")
    # after normalisation R:G:B keep ratio 30:20:10 at the interior
    r, g, b = rgb[1:3, 1:3].mean((0, 1))
    assert r > g > b, (r, g, b)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("PASS", fn.__name__)
    print("\nall", len(fns), "decode tests passed")
