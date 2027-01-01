"""File formats around the first-gen Lytro: LFP containers, the camera's own
.STK focal stacks, and the .128/.048 YUYV thumbnails.

LFP (Lytro Desktop / PlenoptiCam / LF Toolbox container)
    file   = section*            (first section is the 'LFP' file header)
    section= magic[8] version u32-BE (file header 1, others 0) length u32-BE  [sha1 name 80B + data + pad16]
             magic is b'\\x89LF' + kind + b'\\r\\n\\x1a\\n', kind in P (file), M (meta),
             C (chunk). The 'LFP' header carries no payload. LFM is the top JSON;
             LFC chunks are addressed by their 'sha1-…' name from the JSON refs.

Old desktop libraries hold two kinds of .lfp:
  * raw light fields  (the same 12-bit packed frame as the camera's .RAW, plus
    metadata) -> imported as RAW + TXT and fully re-processable;
  * processed stacks  (*-stk.lfp: a few JPEG refocus slices + depth LUT) ->
    imported as a focal stack.

.STK (camera-made focal stack, verified on fw 1.0a208)
    u32 total, u32 ?, u32 ?, u32 ?, u32 count, u32 w, u32 h,
    then `count` x (u32 jpeg_len, jpeg bytes)
"""
from __future__ import annotations
import hashlib
import json
import struct
from dataclasses import dataclass, field

RAW_BYTES = 3280 * 3280 * 3 // 2          # 16,137,600 — one packed F01 frame


# ---- LFP ----------------------------------------------------------------

def _magic(kind: bytes) -> bytes:
    return b"\x89LF" + kind + b"\r\n\x1a\n"


MAGIC_P, MAGIC_M, MAGIC_C = _magic(b"P"), _magic(b"M"), _magic(b"C")


@dataclass
class LFPFile:
    meta: dict                                   # top LFM JSON
    chunks: dict = field(default_factory=dict)   # sha1 name -> bytes

    def chunk_json(self, ref: str):
        return json.loads(self.chunks[ref].decode("utf-8", "replace").rstrip("\x00"))

    def jpegs(self):
        return [c for c in self.chunks.values() if c[:3] == b"\xff\xd8\xff"]

    def raw_frame(self):
        """Return (raw_bytes, frame_metadata_dict, private_meta_dict) or None."""
        frames = _find_frames(self.meta)
        for fr in frames:
            img = self.chunks.get(fr.get("imageRef", ""))
            if img and len(img) >= RAW_BYTES:
                md = self.chunk_json(fr["metadataRef"]) if fr.get("metadataRef") in self.chunks else {}
                pm = (self.chunk_json(fr["privateMetadataRef"])
                      if fr.get("privateMetadataRef") in self.chunks else {})
                return img[:RAW_BYTES], md, pm
        # some files carry the raw without a usable ref: pick the big chunk
        for c in self.chunks.values():
            if len(c) == RAW_BYTES:
                return c, {}, {}
        return None


def _find_frames(meta: dict):
    """The frames of a package: {"picture": {"frameArray"}} up to Lytro Desktop 4,
    {"frames"} in the raw.lfp files of a Lytro Desktop 5 library."""
    try:
        return [fa["frame"] for fa in (meta["frames"] if "frames" in meta
                                       else meta["picture"]["frameArray"])]
    except (KeyError, TypeError):
        return []


def read_lfp(path: str) -> LFPFile:
    data = open(path, "rb").read()
    if data[:8] != MAGIC_P:
        raise ValueError("not an LFP file")
    pos = 16                                    # magic + version + len(0)
    meta, chunks = None, {}
    while pos + 16 <= len(data):
        magic = data[pos:pos + 8]
        length = struct.unpack(">I", data[pos + 12:pos + 16])[0]
        pos += 16
        if magic not in (MAGIC_M, MAGIC_C):
            raise ValueError(f"bad section magic at {pos - 16}")
        name = data[pos:pos + 80].rstrip(b"\x00").decode("ascii", "replace")
        pos += 80
        body = data[pos:pos + length]
        pos += length
        pos += (-pos) % 16                      # sections are 16-byte aligned
        if magic == MAGIC_M and meta is None:
            meta = json.loads(body.decode("utf-8", "replace").rstrip("\x00"))
        else:
            chunks[name] = body
    return LFPFile(meta or {}, chunks)


def _section(magic: bytes, body: bytes) -> bytes:
    name = ("sha1-" + hashlib.sha1(body).hexdigest()).encode("ascii")
    # version 0: Lytro Desktop 5 reads anything else as "Truncated chunk"
    out = magic + struct.pack(">II", 0, len(body)) + name.ljust(80, b"\x00") + body
    return out + b"\x00" * ((-len(out)) % 16)


def sha1_ref(body: bytes) -> str:
    return "sha1-" + hashlib.sha1(body).hexdigest()


def write_lfp(path: str, raw: bytes, txt_json: dict) -> None:
    """Write a raw light-field .lfp (for Lytro Desktop, PlenoptiCam, LF Toolbox).

    `txt_json` is the camera's per-capture .TXT (its master.picture block and
    per-frame metadata are carried over).
    """
    frame = txt_json["master"]["picture"]["frameArray"][0]["frame"]
    md = json.dumps(frame.get("metadata", {}), indent=2).encode()
    pm = json.dumps(frame.get("privateMetadata", {}), indent=2).encode()
    raw = raw[:RAW_BYTES]
    top = {
        "picture": {
            "frameArray": [{"frame": {
                "metadataRef": sha1_ref(md),
                "privateMetadataRef": sha1_ref(pm),
                "imageRef": sha1_ref(raw),
            }, "parameters": {"vendorContent": {"com.lytro.tags": {
                "darkFrame": False, "modulationFrame": False}}}}],
            "viewArray": txt_json["master"]["picture"].get("viewArray", []),
            "accelerationArray": [],
            "derivationArray": [],
        },
        "thumbnailArray": [],
        "version": {"major": 1, "minor": 0, "provisionalDate": "2011-08-03"},
    }
    tj = json.dumps(top, indent=2).encode()
    with open(path, "wb") as f:
        f.write(MAGIC_P + struct.pack(">II", 1, 0))
        f.write(_section(MAGIC_M, tj))
        for body in (raw, md, pm):              # the order Lytro Desktop 4 used
            f.write(_section(MAGIC_C, body))


def lfp_to_txt_json(md: dict, pm: dict) -> dict:
    """Wrap LFP frame metadata into the camera's .TXT layout (for lfp_meta)."""
    return {"master": {"picture": {"frameArray": [{"frame": {
        "metadata": md, "privateMetadata": pm}}]}}}


# ---- camera .STK focal stack -------------------------------------------

def read_stk(data: bytes):
    """Return (width, height, [jpeg_bytes, ...]) from a camera .STK file."""
    count, w, h = struct.unpack("<3I", data[16:28])
    pos, out = 28, []
    for _ in range(count):
        if pos + 4 > len(data):
            break
        n = struct.unpack("<I", data[pos:pos + 4])[0]
        pos += 4
        out.append(data[pos:pos + n])
        pos += n
    return w, h, out


def stk_slices(data: bytes):
    """The camera's own refocus stack as a list of RGB uint8 arrays (near->far order
    as stored). Each STK JPEG is a vertical strip of square slices (fw 1.0a208:
    3 JPEGs of 320x1280 = 12 slices of 320x320)."""
    import io
    import numpy as np
    from PIL import Image
    w, h, jpegs = read_stk(data)
    out = []
    for j in jpegs:
        a = np.asarray(Image.open(io.BytesIO(j)).convert("RGB"))
        side = a.shape[1]
        for y in range(0, a.shape[0] - side + 1, side):
            out.append(a[y:y + side])
    return out


def sharpest_slice(slices):
    """Index of the slice with the most centre-weighted detail (the 'in focus' one)."""
    import numpy as np
    best, idx = -1.0, 0
    for i, s in enumerate(slices):
        g = s.astype(np.float32).mean(-1)
        H, W = g.shape
        c = g[H // 4:3 * H // 4, W // 4:3 * W // 4]
        e = float((np.diff(c, axis=0) ** 2).mean() + (np.diff(c, axis=1) ** 2).mean())
        if e > best:
            best, idx = e, i
    return idx


# ---- .128 / .048 thumbnails (YUYV 4:2:2) --------------------------------

def yuyv_to_rgb(data: bytes, size: int | None = None):
    """Decode a square YUYV thumbnail (.128 = 128x128, .048 = 48x48) to RGB uint8."""
    import numpy as np
    n = len(data) // 2
    s = size or int(round(n ** 0.5))
    f = np.frombuffer(data[:s * s * 2], np.uint8).reshape(s, s // 2, 4).astype(np.float32)
    y = np.stack([f[..., 0], f[..., 2]], -1).reshape(s, s)
    u = np.repeat(f[..., 1], 2, 1) - 128
    v = np.repeat(f[..., 3], 2, 1) - 128
    rgb = np.stack([y + 1.402 * v, y - 0.344 * u - 0.714 * v, y + 1.772 * u], -1)
    return np.clip(rgb, 0, 255).astype(np.uint8)


def read_inf(data: bytes) -> dict:
    """The camera's per-capture .INF (JSON: liked, lastLambda, zuluTime, …)."""
    try:
        return json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        return {}
