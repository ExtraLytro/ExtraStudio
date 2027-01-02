"""Exports. Everything that can carry focus/depth information does:

  image        JPG / PNG / 16-bit TIFF of the current render
  depth        16-bit PNG + 32-bit float TIFF (+ colour preview)
  depth JPEG   JPEG with an embedded Google depth map (GDepth XMP) — opens with
               refocus/lens-blur support in apps that read Google depth photos,
               and the colour + depth pair also works for 3D-photo tools
  living       self-contained interactive HTML: click anywhere to refocus
  animations   focus sweep / perspective "wiggle" as GIF or MP4
  stereo       side-by-side pair and red/cyan anaglyph
  time-lapse   MP4 of many light fields, one focus, deflickered exposure
  lfp          raw light-field .lfp (PlenoptiCam, MATLAB LF Toolbox, ...)
  package      .zip with originals, every sub-aperture view (16-bit TIFF + float
               .npy), focal stack, depth and settings — the full light field
"""
from __future__ import annotations
import base64
import hashlib
import io
import json
import os
import struct
import types
import zipfile

import numpy as np
from PIL import Image

from . import engine
from .engine import View

IMAGE_FORMATS = {"JPEG (*.jpg)": ".jpg", "PNG (*.png)": ".png", "TIFF 16-bit (*.tif)": ".tif"}


def to8(img):
    return (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)


def to16(img):
    return (np.clip(img, 0, 1) * 65535 + 0.5).astype(np.uint16)


def save_image(img, path, quality=95):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".tif", ".tiff"):
        import tifffile
        tifffile.imwrite(path, to16(img), photometric="rgb", compression="zlib")
    elif ext == ".png":
        Image.fromarray(to8(img)).save(path, optimize=True)
    else:
        Image.fromarray(to8(img)).save(path, quality=quality, subsampling=0)
    return path


# ---- depth ------------------------------------------------------------

def normalize_depth(d, conf=None):
    lo, hi = np.percentile(d, [1, 99])
    return np.clip((d - lo) / max(hi - lo, 1e-9), 0, 1).astype(np.float32)


def colorize_depth(n):
    """Perceptual-ish colour ramp (dark blue far -> yellow near)."""
    stops = np.array([[13, 8, 135], [126, 3, 168], [204, 71, 120], [248, 149, 64],
                      [240, 249, 33]], np.float32) / 255
    x = np.clip(n, 0, 1) * (len(stops) - 1)
    i = np.minimum(x.astype(int), len(stops) - 2)
    f = (x - i)[..., None]
    return stops[i] * (1 - f) + stops[i + 1] * f


def depth_picture(depth, sure):
    """Depth in colours, grey where it is unsure."""
    known = sure >= 0.5
    lo, hi = np.percentile(depth[known] if known.mean() > 0.02 else depth, [1, 99])
    col = colorize_depth(np.clip((depth - lo) / max(hi - lo, 1e-9), 0, 1))
    k = np.clip((sure - 0.3) / 0.2, 0, 1)[..., None]
    return (col * k + 0.35 * (1 - k)).astype(np.float32)


def resize_to(a, shape):
    if a.shape[:2] == tuple(shape[:2]):
        return a
    im = Image.fromarray(a.astype(np.float32)) if a.ndim == 2 else Image.fromarray(to8(a))
    im = im.resize((shape[1], shape[0]), Image.BICUBIC)
    out = np.asarray(im).astype(np.float32)
    return out if a.ndim == 2 else out / 255


def save_depth(depth, sure, base):
    import tifffile
    n = normalize_depth(depth)
    Image.fromarray((n * 65535).astype(np.uint16)).save(base + "_depth16.png")
    tifffile.imwrite(base + "_depth.tif", depth.astype(np.float32))
    Image.fromarray(to8(sure)).save(base + "_depth_sure.png")
    Image.fromarray(to8(depth_picture(depth, sure))).save(base + "_depth_preview.png")
    return [base + "_depth16.png", base + "_depth.tif", base + "_depth_sure.png", base + "_depth_preview.png"]


def save_depth_jpeg(img, depth, path, aif=None):
    """JPEG + Google GDepth XMP (depth as RangeInverse PNG, extended XMP)."""
    n = normalize_depth(resize_to(depth, img.shape))
    dpng = io.BytesIO()
    Image.fromarray(to8(n)).save(dpng, "PNG")
    ext_attrs = f'GDepth:Data="{base64.b64encode(dpng.getvalue()).decode()}"'
    if aif is not None:
        ib = io.BytesIO()
        Image.fromarray(to8(aif)).save(ib, "JPEG", quality=92)
        ext_attrs += f' GImage:Data="{base64.b64encode(ib.getvalue()).decode()}"'
    ns = ('xmlns:GDepth="http://ns.google.com/photos/1.0/depthmap/" '
          'xmlns:GImage="http://ns.google.com/photos/1.0/image/" '
          'xmlns:GFocus="http://ns.google.com/photos/1.0/focus/" '
          'xmlns:xmpNote="http://ns.adobe.com/xmp/note/"')
    ext_xmp = (f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               f'<rdf:Description rdf:about="" {ns} {ext_attrs}/></rdf:RDF></x:xmpmeta>').encode()
    guid = hashlib.md5(ext_xmp).hexdigest().upper()
    std = (f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           f'<rdf:Description rdf:about="" {ns} GFocus:BlurAtInfinity="0.03" GFocus:FocalDistance="5" '
           f'GFocus:FocalPointX="0.5" GFocus:FocalPointY="0.5" '
           f'GDepth:Format="RangeInverse" GDepth:Near="1" GDepth:Far="10" GDepth:Mime="image/png" '
           + ('GImage:Mime="image/jpeg" ' if aif is not None else '')
           + f'xmpNote:HasExtendedXMP="{guid}"/></rdf:RDF></x:xmpmeta>').encode()
    segs = [_app1(b"http://ns.adobe.com/xap/1.0/\x00" + std)]
    hdr = b"http://ns.adobe.com/xmp/extension/\x00" + guid.encode()
    for off in range(0, len(ext_xmp), 65000):
        part = ext_xmp[off:off + 65000]
        segs.append(_app1(hdr + struct.pack(">II", len(ext_xmp), off) + part))
    jb = io.BytesIO()
    Image.fromarray(to8(img)).save(jb, "JPEG", quality=95, subsampling=0)
    j = jb.getvalue()
    pos = 2
    if j[2:4] == b"\xff\xe0":                       # keep JFIF APP0 first
        pos = 4 + struct.unpack(">H", j[4:6])[0]
    with open(path, "wb") as f:
        f.write(j[:pos] + b"".join(segs) + j[pos:])
    return path


def _app1(payload):
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


# ---- renders for animations / stereo ------------------------------------

def _finish(lf, lin, edits, up):
    up = 2 if up is None else up
    img = lf.develop(lin, edits)
    if up > 1:
        from .upscale import lanczos
        img = lanczos(img, up)
    return img


def _renderer(lf, edits, up=None, progress=None):
    """(view -> display picture, progress for the frames). At 3x where the sensor pixels are
    there (studio.live), unless a size `up` is asked for; making that ready comes first."""
    def small(view):
        return _finish(lf, lf.render_linear(view), edits, up)
    if up is not None or not isinstance(lf, engine.LightField):
        return small, progress
    fresh = lf.live is None
    if not lf.prepare_live(progress=(lambda p: progress(0.5 * p)) if progress else None):
        return small, progress
    return (lambda view: lf.render_live(view, edits)[0]), \
        (lambda p: progress(0.5 + 0.5 * p)) if progress and fresh else progress


def focus_sweep_frames(lf, edits, n=24, aperture=99.0, up=None, progress=None):
    lo, hi = getattr(lf, "slope_range", engine.SLOPE_RANGE)
    slopes = np.concatenate([np.linspace(lo, hi, n // 2), np.linspace(hi, lo, n - n // 2)])
    render, progress = _renderer(lf, edits, up, progress)
    out = []
    for i, s in enumerate(slopes):
        out.append(render(View(slope=float(s), aperture=aperture)))
        if progress:
            progress((i + 1) / n)
    return out


def wiggle_frames(lf, edits, slope, n=24, up=None, progress=None, radius=None):
    r = radius if radius is not None else lf.c * 0.75
    render, progress = _renderer(lf, edits, up, progress)
    out = []
    for i in range(n):
        t = 2 * np.pi * i / n
        v = View(slope=slope, aperture=0.0, u=float(r * np.sin(t)), v=float(r * np.cos(t)))
        out.append(render(v))
        if progress:
            progress((i + 1) / n)
    # parallax only: lock colour and the low-frequency brightness so the
    # per-view chromatic/vignetting differences don't flash (ExtraLytro lffx)
    from extralytro import lffx
    return lffx.lock_chroma(out)


GIF_SIDE = 660              # px: a GIF stores every frame almost whole, and gets huge beyond this


def save_animation(frames, path, fps=12):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".gif":
        ims = [Image.fromarray(to8(f)) for f in frames]
        for im in ims:
            im.thumbnail((GIF_SIDE, GIF_SIDE), Image.LANCZOS)
        ims[0].save(path, save_all=True, append_images=ims[1:], duration=int(1000 / fps),
                    loop=0, optimize=True)
    else:
        import imageio.v2 as imageio
        w = imageio.get_writer(path, fps=fps, codec="libx264", quality=8, macro_block_size=2)
        for f in frames:
            h, wd = f.shape[0] // 2 * 2, f.shape[1] // 2 * 2
            w.append_data(to8(f[:h, :wd]))
        w.close()
    return path


def saved_view_edits(item, lf):
    """The focus/viewpoint and edits a photo opens with in the editor: the user's
    saved ones, else auto-focus and the capture's auto-rotation."""
    from .editor import _view_is_users, saved_view
    ed = item.edits()
    view = saved_view(ed, lf) if _view_is_users(ed) \
        else View(slope=lf.autofocus(), aperture=lf.c + 1)
    edits = engine.Edits.from_saved(ed)
    if not ed.get("edits"):
        try:
            from extralytro import lfp_meta
            edits.rotate = int(lfp_meta.capture_info(item.txt).get("rotation") or 0)
        except Exception:                 # noqa: BLE001
            pass
    return view, edits


def deflicker(exposures, radius=2):
    """Smooth per-frame auto-exposure gains over +-radius frames (mean of the
    log), so a time-lapse follows real light changes without flickering."""
    e = np.log(np.maximum(np.asarray(exposures, np.float64), 1e-9))
    out = [e[max(0, i - radius):i + radius + 1].mean() for i in range(len(e))]
    return np.exp(out)


def frame_order(items):
    """Time-lapse frames in shooting order (index, then capture date)."""
    return sorted(items, key=lambda it: ((it.meta.get("timelapse") or {}).get("index", 1e9),
                                         it.date, it.path))


def timelapse_video(items, path, fps=12, up=2, progress=None, load=None):
    """Render light fields as one video, all frames with the same focus/view and
    edits (the first frame's, as the editor would open it) and a smoothed
    exposure. Pass 1 decodes each photo once and keeps a 1x linear render
    (float16) plus its colour data; pass 2 develops and streams to an MP4."""
    load = load or (lambda it: engine.load(it.raw, it.txt, cache_dir=it.cache_dir))
    items = frame_order(items)
    say = progress or (lambda *_: None)
    lins, devs, view, edits = [], [], None, None
    for i, it in enumerate(items):
        say(f"Rendering {it.name} ({i + 1}/{len(items)})")
        lf = load(it)
        if view is None:
            view, edits = saved_view_edits(it, lf)
        lins.append(lf.render_linear(view).astype(np.float16))
        devs.append(_Developer(lf))
        say(0.8 * (i + 1) / len(items))
    for d, e in zip(devs, deflicker([d.exposure for d in devs])):
        d.exposure = float(e)
    gains = np.stack([deflicker([d.wb[c] for d in devs]) for c in range(3)], 1)
    for d, g in zip(devs, gains):
        d.wb = tuple(g)
    h = min(x.shape[0] for x in lins)
    w = min(x.shape[1] for x in lins)
    import imageio.v2 as imageio
    wr = imageio.get_writer(path, fps=fps, codec="libx264", quality=8, macro_block_size=2)
    try:
        for i, (lin, d) in enumerate(zip(lins, devs)):
            img = _finish(d, lin[:h, :w].astype(np.float32), edits, up)
            hh, ww = img.shape[0] // 2 * 2, img.shape[1] // 2 * 2
            wr.append_data(to8(img[:hh, :ww]))
            say(0.8 + 0.2 * (i + 1) / len(items))
    finally:
        wr.close()
    return path


class _Developer:
    """What develop() needs from a LightField, without keeping its views."""

    def __init__(self, lf):
        self.cap = types.SimpleNamespace(color=lf.cap.color)
        self.exposure, self.white = lf.exposure, lf.white
        self.wb = lf.wb if lf.cap.color is not None else (1.0, 1.0, 1.0)
        self.pale, self.sensor_gain = lf.pale, lf.sensor_gain
        self.ref = None

    develop = engine.LightField.develop
    _finish_display = engine.LightField._finish_display
    brightened = engine.LightField.brightened


def stereo_pair(lf, edits, slope, up=None, baseline=None, progress=None):
    b = baseline if baseline is not None else lf.c * 0.8
    render, _ = _renderer(lf, edits, up, progress)
    return tuple(render(View(slope=slope, aperture=1.2, v=v)) for v in (-b, b))


def save_stereo(left, right, base):
    sbs = np.concatenate([left, right], axis=1)
    save_image(sbs, base + "_stereo_sbs.jpg")
    gl = left @ np.array([0.299, 0.587, 0.114], np.float32)
    ana = np.stack([gl, right[..., 1], right[..., 2]], -1)
    save_image(ana, base + "_anaglyph.jpg")
    return [base + "_stereo_sbs.jpg", base + "_anaglyph.jpg"]


# ---- living picture -------------------------------------------------------

_LIVING_HTML = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>%TITLE%</title>
<style>body{margin:0;background:#111;color:#ddd;font:14px system-ui;display:flex;
flex-direction:column;align-items:center;min-height:100vh;justify-content:center}
#w{position:relative;max-width:min(92vw,92vh);width:%W%px;cursor:crosshair}
#w img{position:absolute;inset:0;width:100%;height:100%;opacity:0;transition:opacity .25s}
#w img.on{opacity:1}#w:before{content:"";display:block;padding-top:%AR%%}
p{opacity:.6}</style></head><body><div id="w">%IMGS%</div>
<p>Click to refocus &middot; made with ExtraStudio</p><script>
const M=%MAP%,MW=%MW%,MH=%MH%,imgs=[...document.querySelectorAll('#w img')];let cur=%START%;
function show(k){imgs[cur].classList.remove('on');cur=k;imgs[k].classList.add('on')}
function go(t){const s=t>cur?1:-1;const step=()=>{if(cur!==t){show(cur+s);setTimeout(step,40)}};step()}
show(cur);document.getElementById('w').addEventListener('click',e=>{const r=e.currentTarget.getBoundingClientRect();
const x=Math.floor((e.clientX-r.left)/r.width*MW),y=Math.floor((e.clientY-r.top)/r.height*MH);go(M[y*MW+x])});
</script></body></html>"""


def living_picture(lf, edits, path, title="Living picture", n=12, up=None, progress=None):
    render, progress = _renderer(lf, edits, up, progress)
    slopes, frames = lf.focal_stack(n, progress=(lambda p: progress(0.5 * p)) if progress else None)
    imgs, tags = [], []
    for s in slopes:
        img = render(View(slope=float(s)))
        if progress:
            progress(0.5 + 0.5 * (len(imgs) + 1) / n)
        b = io.BytesIO()
        Image.fromarray(to8(img)).save(b, "JPEG", quality=88)
        tags.append(f'<img src="data:image/jpeg;base64,{base64.b64encode(b.getvalue()).decode()}">')
        imgs.append(img)
    # which slice is sharpest around each point (coarse 48x48 map)
    sh = np.stack([engine._box(engine._box(engine._sharpness(f), 7), 7) for f in frames])
    best = np.argmax(sh, 0)
    if lf.live is not None and up is None:      # where the views agree: surer than sharpness
        best = np.abs(lf.live.slope[..., None] - slopes).argmin(-1)
    mh = mw = 48
    H, W = best.shape
    ys = (np.arange(mh) + 0.5) * H / mh
    xs = (np.arange(mw) + 0.5) * W / mw
    m = best[ys.astype(int)[:, None], xs.astype(int)[None, :]]
    h, w = imgs[0].shape[:2]
    html = (_LIVING_HTML.replace("%TITLE%", title).replace("%IMGS%", "".join(tags))
            .replace("%MAP%", json.dumps(m.ravel().tolist())).replace("%MW%", str(mw))
            .replace("%MH%", str(mh)).replace("%W%", str(w))
            .replace("%AR%", f"{100 * h / w:.3f}").replace("%START%", str(n // 2)))
    with open(path, "w", encoding="utf-8") as fp:
        fp.write(html)
    return path


# ---- raw formats ---------------------------------------------------------

def save_lfp(item, path):
    from extralytro import formats
    if item.meta.get("focus_merge"):
        raise ValueError("This is a focus merge of several photos; a .lfp holds one. "
                         "Export images, or a package, or the original frames.")
    if item.file("RAW") is None:
        raise ValueError("This is an HDR merge, which has no camera RAW to put in a .lfp. "
                         "Export images, or a package (which includes the HDR frame).")
    raw = open(item.raw, "rb").read()
    txt = json.load(open(item.txt, encoding="utf-8", errors="replace"))
    formats.write_lfp(path, raw, txt)
    return path


def save_package(lf, item, edits, view, path, progress=None):
    """Zip with everything needed to re-render or analyse the light field."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for ext in ("RAW", "NPY", "GRID.json", "FOCUS.json", "TXT", "JPG", "STK", "INF"):
            p = item.file(ext) if item else None
            if p:
                z.write(p, "original/" + os.path.basename(p))
        S = lf.S
        for a in range(S):
            for b in range(S):
                img = lf.develop(lf.R[a, b], edits)
                bio = io.BytesIO()
                import tifffile
                tifffile.imwrite(bio, to16(img), photometric="rgb", compression="zlib")
                z.writestr(f"views/view_{a:02d}_{b:02d}.tif", bio.getvalue())
            if progress:
                progress(0.5 * (a + 1) / S)
        bio = io.BytesIO()
        np.save(bio, lf.R.astype(np.float16))
        z.writestr("views_linear_float16.npy", bio.getvalue())
        d, c = lf.depth_map(progress=(lambda p: progress(0.5 + 0.4 * p)) if progress else None)
        import tifffile
        for name, arr in (("depth.tif", d), ("depth_confidence.tif", c)):
            bio = io.BytesIO()
            tifffile.imwrite(bio, arr.astype(np.float32))
            z.writestr(name, bio.getvalue())
        slopes, frames = lf.stack if lf.stack is not None else lf.focal_stack(12)
        for i, (s, f) in enumerate(zip(slopes, frames)):
            bio = io.BytesIO()
            Image.fromarray(to8(lf.develop(f, edits))).save(bio, "JPEG", quality=92)
            z.writestr(f"focal_stack/slice_{i:02d}_slope_{s:+.3f}.jpg", bio.getvalue())
        g = lf.cap.grid
        z.writestr("settings.json", json.dumps({
            "view": view.to_dict(), "edits": edits.to_dict(),
            "grid": {"pitch": g.pitch, "oy": g.oy, "ox": g.ox, "ny": g.ny, "nx": g.nx,
                     "rotation": g.rotation, "hexgrid": g.hexgrid, "row_pitch": g.row_pitch},
            "views": {"S": S, "layout": "view_<row>_<col>, centre = (S-1)/2"},
            "slope_range": list(getattr(lf, "slope_range", engine.SLOPE_RANGE)),
            # wider than slope_range where something lay far behind a close-up
            "focal_stack_slopes": [round(float(s), 4) for s in slopes]}, indent=2))
        z.writestr("README.txt", (
            "ExtraLytro light-field package\n\n"
            "original/      untouched camera files (RAW = 3280x3280 12-bit packed, TXT = metadata)\n"
            "views/         every sub-aperture view, 16-bit TIFF, developed sRGB\n"
            "views_linear_float16.npy  same views, linear RGB, shape (S,S,H,W,3)\n"
            "focal_stack/   refocused slices (slope in filename)\n"
            "depth.tif      relative depth (larger = nearer), float32; depth_confidence.tif\n"
            "settings.json  focus / aperture / viewpoint and edits used\n"))
        if progress:
            progress(1.0)
    return path

