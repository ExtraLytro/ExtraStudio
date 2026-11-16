"""Read the first-gen Lytro raw sensor frame.

The F01 sensor frame is 3280 x 3280, 12 bits per pixel, packed two pixels into
three bytes. Two nibble orderings exist in the wild; the default here ("msb")
matches the common Lytro layout. `unpack12` and `pack12` are exact inverses so
the round trip is testable offline. Confirm the ordering against a real frame by
checking that a flat/white capture decodes without a checkerboard pattern; if it
looks wrong, pass order="lsb".

Bayer pattern on the F01 is GRBG at the (0,0) origin per community decoders; the
decoder exposes this as a parameter so it can be corrected if a unit differs.
"""
from __future__ import annotations
import numpy as np

WIDTH = 3280
HEIGHT = 3280


def unpack12(packed: bytes, order: str = "msb") -> np.ndarray:
    """Unpack 12-bit packed bytes to a 1-D uint16 array (values 0..4095)."""
    b = np.frombuffer(packed, dtype=np.uint8)
    if b.size % 3:
        b = b[: b.size - (b.size % 3)]
    b = b.reshape(-1, 3).astype(np.uint16)
    out = np.empty((b.shape[0], 2), dtype=np.uint16)
    if order == "msb":
        out[:, 0] = (b[:, 0] << 4) | (b[:, 1] >> 4)
        out[:, 1] = ((b[:, 1] & 0x0F) << 8) | b[:, 2]
    elif order == "lsb":
        out[:, 0] = b[:, 0] | ((b[:, 1] & 0x0F) << 8)
        out[:, 1] = (b[:, 1] >> 4) | (b[:, 2] << 4)
    else:
        raise ValueError("order must be 'msb' or 'lsb'")
    return out.reshape(-1)


def pack12(pixels: np.ndarray, order: str = "msb") -> bytes:
    """Exact inverse of unpack12 (for tests / synthetic frames)."""
    p = np.asarray(pixels, dtype=np.uint16).reshape(-1)
    if p.size % 2:
        p = p[:-1]
    p = p.reshape(-1, 2)
    b = np.empty((p.shape[0], 3), dtype=np.uint8)
    if order == "msb":
        b[:, 0] = (p[:, 0] >> 4) & 0xFF
        b[:, 1] = (((p[:, 0] & 0x0F) << 4) | (p[:, 1] >> 8)) & 0xFF
        b[:, 2] = p[:, 1] & 0xFF
    elif order == "lsb":
        b[:, 0] = p[:, 0] & 0xFF
        b[:, 1] = (((p[:, 0] >> 8) & 0x0F) | ((p[:, 1] & 0x0F) << 4)) & 0xFF
        b[:, 2] = (p[:, 1] >> 4) & 0xFF
    else:
        raise ValueError("order must be 'msb' or 'lsb'")
    return b.tobytes()


def load_raw(path: str, width=WIDTH, height=HEIGHT, order="msb") -> np.ndarray:
    """Load a packed .raw file into a (height, width) uint16 image."""
    with open(path, "rb") as f:
        data = f.read()
    px = unpack12(data, order=order)
    need = width * height
    if px.size < need:
        raise ValueError(f"raw too short: {px.size} px, need {need}")
    return px[:need].reshape(height, width)


def to8(img16: np.ndarray, bits=12) -> np.ndarray:
    """Scale a <bits>-bit image down to uint8 for preview/saving."""
    return (np.clip(img16, 0, (1 << bits) - 1) >> (bits - 8)).astype(np.uint8)
