"""Photo library: one folder per capture, originals never modified.

    <root>/<camera serial | Imported>/<DCIMfolder>_<IMG_xxxx>/
        IMG_xxxx.RAW .TXT .JPG .STK .INF .128 ...   untouched camera originals
        item.json        catalogue info (kind, dates, rating, source, ...)
        edits.json       non-destructive settings (focus, aperture, viewpoint, edits)
        thumb.jpg        library thumbnail
        cache/           decoded light field (safe to delete)

Kinds: "raw" (full light field: refocus/depth/super-res), "stack" (a focal
stack only, e.g. old processed .lfp files), "image" (flat image only).
An HDR merge of a bracket is a "raw" item whose sensor frame is <stem>.NPY
(float, see extralytro.hdr) instead of <stem>.RAW; item.json has "hdr".
A merged focus bracket is a "raw" item holding copies of every frame (<stem>.RAW
is the farthest-focused one, <stem>_F<i>.RAW the others) and <stem>.FOCUS.json
(alignment + refocus offsets, see studio.focusmerge); item.json has "focus_merge".
"""
from __future__ import annotations
import datetime as dt
import glob
import json
import math
import os
import re
import shutil

import numpy as np

from PIL import Image

from extralytro import camops, darkframe, formats, hotpixel, lfp_meta

THUMB = 512


def default_root():
    pics = os.path.join(os.path.expanduser("~"), "Pictures")
    return os.path.join(pics if os.path.isdir(pics) else os.path.expanduser("~"),
                        "ExtraLytro Library")


class Item:
    def __init__(self, path):
        self.path = path
        self.meta = _read_json(os.path.join(path, "item.json"))

    @property
    def name(self):
        return self.meta.get("title") or os.path.basename(self.path)

    @property
    def kind(self):
        return self.meta.get("kind", "raw")

    @property
    def stem(self):
        return self.meta.get("stem", "")

    def file(self, ext):
        p = os.path.join(self.path, f"{self.stem}.{ext}")
        return p if os.path.exists(p) else None

    @property
    def raw(self):
        """The sensor frame: the camera .RAW, or an HDR merge's .NPY."""
        return self.file("RAW") or self.file("NPY")

    @property
    def is_hdr(self):
        return bool(self.meta.get("hdr")) and self.file("NPY") is not None

    @property
    def txt(self):
        return self.file("TXT")

    @property
    def thumb(self):
        p = os.path.join(self.path, "thumb.jpg")
        return p if os.path.exists(p) else None

    @property
    def cache_dir(self):
        return os.path.join(self.path, "cache")

    def stack_files(self):
        return sorted(glob.glob(os.path.join(self.path, "stack_*.jpg")))

    def edits(self):
        return _read_json(os.path.join(self.path, "edits.json"))

    def save_edits(self, d):
        _write_json(os.path.join(self.path, "edits.json"), d)

    def save_meta(self):
        _write_json(os.path.join(self.path, "item.json"), self.meta)

    @property
    def date(self):
        return self.meta.get("captured", "")


class Library:
    def __init__(self, root=None):
        self.root = root or default_root()
        os.makedirs(self.root, exist_ok=True)

    @property
    def root(self):
        return self._root

    @root.setter
    def root(self, path):
        self._root = path
        hotpixel.register_dir(self.calibration_dir)   # decode finds each camera's map

    @property
    def calibration_dir(self):
        """Per-camera calibration Studio keeps (hot-pixel maps): <root>/_calibration."""
        return os.path.join(self._root, "_calibration")

    def items(self, hidden=False):
        """Library items, newest first. Dark frames attached to a photo are
        hidden (`hidden=True` lists them too)."""
        out = []
        for p in glob.glob(os.path.join(self.root, "*", "*", "item.json")):
            it = Item(os.path.dirname(p))
            if it.meta.get("dark_for") and not hidden:
                continue
            if it.meta.get("thumb_v", 1) < THUMB_VERSION:   # older honeycomb thumbs
                make_thumb(it)
            out.append(it)
        out.sort(key=lambda i: (i.date, i.path), reverse=True)
        return out

    def item_dir(self, serial, folder, stem):
        """The first item folder for a camera name. See capture_dirs()."""
        return os.path.join(self.root, serial or "Imported", f"{folder}_{stem}")

    # -- camera names ----------------------------------------------------------
    # The camera hands out IMG numbers again after photos are deleted, so a name
    # doesn't identify a photo. The first photo with a name gets <folder>_<stem>;
    # a later, different photo with the same name gets <folder>_<stem>~<capture
    # time>. (Found 2026-12-08: importing a reused name into the old item kept
    # the old RAW, which has the same size, and overwrote the old .TXT.)
    def capture_dirs(self, serial, folder, stem):
        """Every item folder for this camera name, oldest name first."""
        base = self.item_dir(serial, folder, stem)
        out = [base] if os.path.isdir(base) else []
        more = glob.glob(glob.escape(base) + REUSE_SEP + "*")
        return out + sorted(d for d in more if REUSE_TAG.fullmatch(
            os.path.basename(d)[len(os.path.basename(base)) + 1:]))   # not "…~tag_FOCUS"

    def find(self, serial, folder, stem):
        """The item for a camera name; if the camera reused the name, the most
        recently imported one (the one a just-imported dark frame belongs to)."""
        items = [Item(d) for d in self.capture_dirs(serial, folder, stem)
                 if os.path.exists(os.path.join(d, "item.json"))]
        if not items:
            return None
        # "imported" has 1 s resolution; on a tie the later name is the newer photo
        return max(enumerate(items), key=lambda p: (p[1].meta.get("imported", ""), p[0]))[1]

    def holding(self, serial, cap):
        """The item folder holding every file of camera capture `cap` at the
        camera's sizes, or None. Photos differ in their .TXT/.JPG/.INF sizes, so
        an older photo with the same name doesn't count."""
        for d in self.capture_dirs(serial, cap.folder, cap.stem):
            if camops.verified_locally(cap, d):
                return d
        return None

    def unfinished(self, serial, cap):
        """True if an import of `cap` was cut short: a folder with some of its files
        but no item.json, which is written last."""
        return any(not os.path.exists(os.path.join(d, "item.json")) and _sizes_agree(cap, d)
                   for d in self.capture_dirs(serial, cap.folder, cap.stem))

    def dir_for_capture(self, serial, cap, txt=None):
        """Where to import camera capture `cap`: the folder that already holds
        this photo (so an interrupted import resumes), else a new one. `txt` is
        the camera's .TXT; it tells two photos apart for certain. Without it,
        the sizes of the files both sides have decide."""
        for d in self.capture_dirs(serial, cap.folder, cap.stem):
            local = os.path.join(d, f"{cap.stem}.TXT")
            if txt is not None and os.path.exists(local):
                with open(local, "rb") as f:
                    if f.read() == txt:
                        return d
                continue
            if _sizes_agree(cap, d):
                return d
        base = self.item_dir(serial, cap.folder, cap.stem)
        if not os.path.exists(base):
            return base
        tag = _capture_tag(txt)
        d, n = f"{base}{REUSE_SEP}{tag}", 2
        while os.path.exists(d):
            d, n = f"{base}{REUSE_SEP}{tag}-{n}", n + 1
        return d

    # -- finalize / import -------------------------------------------------
    def finalize(self, d, stem, serial="", folder="", source="camera"):
        """Write item.json + thumbnail for a folder whose originals are in place."""
        item = Item(d)
        m = item.meta
        m.setdefault("imported", dt.datetime.now().isoformat(timespec="seconds"))
        m.update(stem=stem, serial=serial, cam_folder=folder, source=source)
        raw = os.path.join(d, f"{stem}.RAW")
        if os.path.exists(raw) and os.path.exists(os.path.join(d, f"{stem}.TXT")):
            m["kind"] = "raw"
        elif glob.glob(os.path.join(d, "stack_*.jpg")):
            m["kind"] = "stack"
        else:
            m["kind"] = "image"
        inf = os.path.join(d, f"{stem}.INF")
        if os.path.exists(inf):
            info = formats.read_inf(open(inf, "rb").read())
            m.setdefault("captured", info.get("zuluTime", ""))
            m.setdefault("liked", bool(info.get("liked", False)))
            if "lastLambda" in info:
                m["camera_lambda"] = info["lastLambda"]
        if not m.get("captured"):
            src = raw if os.path.exists(raw) else d
            m["captured"] = dt.datetime.fromtimestamp(os.path.getmtime(src)).isoformat(timespec="seconds")
        _write_json(os.path.join(d, "item.json"), m)
        make_thumb(item)
        return Item(d)

    def import_capture_folder(self, src_dir, stem, serial="Imported", folder="LOCAL",
                              move=False):
        """Copy every IMG_xxxx.* original from a folder (e.g. a camera backup)."""
        srcs = glob.glob(os.path.join(src_dir, stem + ".*"))
        cap = camops.Capture(folder, stem, {os.path.splitext(f)[1][1:].upper():
                                            os.path.getsize(f) for f in srcs})
        txt = next((f for f in srcs if f.upper().endswith(".TXT")), None)
        if txt:
            with open(txt, "rb") as fh:
                txt = fh.read()
        d = self.dir_for_capture(serial, cap, txt)
        os.makedirs(d, exist_ok=True)
        for f in srcs:
            dst = os.path.join(d, os.path.basename(f).upper().replace(stem.upper(), stem))
            if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(f):
                (shutil.move if move else shutil.copy2)(f, dst)
        return self.finalize(d, stem, serial, folder, source=src_dir)

    def import_lfp(self, path):
        """Import an old Lytro Desktop / camera .lfp (raw or processed stack)."""
        lfp = formats.read_lfp(path)
        base = os.path.splitext(os.path.basename(path))[0]
        stem = base.replace("-stk", "").replace(" ", "_")[:40]
        d = self.item_dir("Imported", "LFP", stem)
        os.makedirs(d, exist_ok=True)
        shutil.copy2(path, os.path.join(d, os.path.basename(path)))   # keep the original
        got = lfp.raw_frame()
        if got:
            raw, md, pm = got
            open(os.path.join(d, f"{stem}.RAW"), "wb").write(raw)
            txt = formats.lfp_to_txt_json(md, pm)
            _write_json(os.path.join(d, f"{stem}.TXT"), txt)
        else:
            for i, j in enumerate(lfp.jpegs()):
                open(os.path.join(d, f"stack_{i:02d}.jpg"), "wb").write(j)
        return self.finalize(d, stem, "Imported", "LFP", source=path)

    def import_path(self, path, progress=None):
        """Import a file or a whole folder tree (.lfp files, RAW+TXT captures)."""
        files = []
        if os.path.isdir(path):
            for dp, _, fs in os.walk(path):
                if os.path.abspath(dp).startswith(os.path.abspath(self.root)):
                    continue
                files += [os.path.join(dp, f) for f in fs]
        else:
            files = [path]
        jobs = []
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext == ".lfp" or ext == ".lfr":
                jobs.append(("lfp", f))
            elif ext == ".raw" and os.path.exists(os.path.splitext(f)[0] + ".TXT") or \
                    ext == ".raw" and os.path.exists(os.path.splitext(f)[0] + ".txt"):
                jobs.append(("raw", f))
        out = []
        for n, (k, f) in enumerate(jobs):
            try:
                if k == "lfp":
                    out.append(self.import_lfp(f))
                else:
                    stem = os.path.splitext(os.path.basename(f))[0].upper()
                    folder = os.path.basename(os.path.dirname(f)) or "LOCAL"
                    serial = _guess_serial(f)
                    out.append(self.import_capture_folder(os.path.dirname(f), stem,
                                                          serial, folder))
            except Exception as e:     # noqa: BLE001 - keep importing the rest
                out.append(e)
            if progress:
                progress(n + 1, len(jobs), f)
        return out

    def delete(self, item: Item):
        shutil.rmtree(item.path)
        dk = item.meta.get("dark_frame")
        if dk:                      # its dark frame lives on only as a hidden item
            dd = item.meta.get("dark_dir")
            d = (os.path.join(os.path.dirname(item.path), dd) if dd else
                 self.item_dir(item.meta.get("serial"), item.meta.get("cam_folder"), dk))
            if os.path.exists(d) and Item(d).meta.get("dark_for") == item.stem:
                shutil.rmtree(d)

    # -- dark frames ---------------------------------------------------------
    def link_dark(self, item: Item):
        """Pair a just-imported capture with its live dark frame.

        A dark frame (darkFrame: true in its .TXT, see extralytro.darkframe) is
        shot right after its photo, so it is the next IMG number in the same
        camera folder, with the same shutter time and ISO. Whichever of the two
        arrives second makes the pair: the dark frame's RAW/TXT are linked into
        the photo's folder as <stem>.DARK.RAW/.TXT (decode picks them up there),
        and the dark frame's own item is hidden but kept, so the camera copy
        still counts as imported. Returns the photo item if a pair was made."""
        if not item.txt or item.meta.get("kind") != "raw":
            return None
        serial, folder = item.meta.get("serial"), item.meta.get("cam_folder")
        try:
            num = int(item.stem.split("_")[-1])
        except ValueError:
            return None
        if darkframe.is_dark_txt(item.txt):
            item.meta.setdefault("title", f"Dark frame ({item.stem})")
            item.meta["dark"] = True
            item.save_meta()
            # a bracket's dark frames come after the whole bracket, maybe in a new
            # camera folder: they say whose they are ("folder/stem")
            of = item.meta.get("dark_of") or f"{folder}/IMG_{num - 1:04d}"
            pfolder, _, pstem = of.rpartition("/")
            photo, dark = self.find(serial, pfolder or folder, pstem), item
        else:
            photo, dark = item, self.find(serial, folder, f"IMG_{num + 1:04d}")
            if dark is not None and dark.meta.get("dark_of") not in (None, f"{folder}/{item.stem}"):
                dark = None
        if photo is None or dark is None or not dark.meta.get("dark") or dark.meta.get("dark_for"):
            return None
        if photo.meta.get("dark") or not photo.txt or photo.meta.get("kind") != "raw":
            return None
        if not darkframe.exposure_matches(lfp_meta.capture_info(photo.txt),
                                          lfp_meta.capture_info(dark.txt)):
            return None
        for ext in ("RAW", "TXT"):
            src = dark.file(ext)
            dst = os.path.join(photo.path, f"{photo.stem}{darkframe.SUFFIX}.{ext}")
            if os.path.exists(dst):
                os.remove(dst)
            try:
                os.link(src, dst)             # same volume: no second 16 MB copy
            except OSError:
                shutil.copy2(src, dst)
        photo.meta["dark_frame"] = dark.stem
        photo.meta["dark_dir"] = os.path.basename(dark.path)    # the name may be reused
        photo.save_meta()
        dark.meta["dark_for"] = photo.stem
        dark.save_meta()
        return photo

    # -- time-lapse ----------------------------------------------------------
    def timelapse_set(self, items):
        """Light fields for a time-lapse video: every frame of the time-lapse(s)
        the selected items belong to, plus any other selected light fields."""
        ids = {(it.meta.get("serial"), it.meta["timelapse"].get("id"))
               for it in items if it.meta.get("timelapse")}
        out = {it.path: it for it in items if it.kind == "raw" and it.raw}
        if ids:
            for it in self.items():
                t = it.meta.get("timelapse")
                if t and (it.meta.get("serial"), t.get("id")) in ids and it.raw:
                    out[it.path] = it
        return list(out.values())

    # -- HDR ---------------------------------------------------------------
    def bracket_set(self, items):
        """The light fields to merge for a selection: every frame of the
        bracket(s) the selected items belong to, plus any other selected light
        fields. Sorted with the reference (bracket 0 EV frame) first."""
        ids = {(it.meta.get("serial"), it.meta["bracket"].get("id"))
               for it in items if it.meta.get("bracket")}
        out = {it.path: it for it in items if it.kind == "raw" and not it.is_hdr
               and it.raw}
        if ids:
            for it in self.items():
                b = it.meta.get("bracket")
                if b and (it.meta.get("serial"), b.get("id")) in ids and it.raw \
                        and not it.is_hdr:
                    out[it.path] = it

        def key(it):
            b = it.meta.get("bracket") or {}
            return (abs(b.get("ev", 0.0)) if b else 99, b.get("index", 0), it.path)
        return sorted(out.values(), key=key)

    # -- focus brackets ------------------------------------------------------
    def focus_set(self, items):
        """Every frame of the focus bracket(s) the selected items belong to,
        farthest focus first."""
        ids = {(it.meta.get("serial"), it.meta["focus_bracket"].get("id"))
               for it in items if it.meta.get("focus_bracket")}
        out = {}
        for it in self.items() if ids else []:
            fb = it.meta.get("focus_bracket")
            if fb and (it.meta.get("serial"), fb.get("id")) in ids and it.raw                     and not it.is_hdr:
                out[it.path] = it
        return sorted(out.values(), key=lambda it: (it.meta["focus_bracket"].get("index", 0),
                                                   it.path))

    def merge_focus(self, items, progress=None):
        """Merge a focus bracket into one light field with a longer refocus
        range (studio.focusmerge): a new item with copies of every frame."""
        from . import engine, focusmerge
        say = progress or (lambda *_: None)
        if len(items) < 2:
            raise ValueError("Select a photo of a focus bracket (Camera tab → Lens → "
                             "Take a focus bracket): the whole bracket is used.")
        ref = items[0]
        say(f"Loading {len(items)} frames…")
        lfs = [engine.load(it.raw, it.txt, cache_dir=it.cache_dir) for it in items]
        lams = []
        for it in items:
            try:
                lams.append(lfp_meta.capture_info(it.txt).get("infinity_lambda"))
            except Exception:      # noqa: BLE001
                lams.append(None)
        frames = focusmerge.measure(lfs, lams, progress=say)
        del lfs
        serial = ref.meta.get("serial") or "Imported"
        folder = ref.meta.get("cam_folder") or "LOCAL"
        stem = f"{ref.stem}_FOCUS"
        d = _merged_dir(ref, "_FOCUS")
        if os.path.exists(d):
            shutil.rmtree(d)
        os.makedirs(os.path.join(d, "cache"))
        say("Copying the frames…")
        files = []
        for i, it in enumerate(items):
            if i == 0:          # the reference keeps all its originals (INF, STK, ...)
                for f in glob.glob(os.path.join(it.path, f"{it.stem}.*")):
                    shutil.copy2(f, os.path.join(d, stem + os.path.basename(f)[len(it.stem):]))
                name = stem
            else:
                name = f"{stem}_F{i}"
                for ext in ("RAW", "TXT"):
                    shutil.copy2(it.file(ext), os.path.join(d, f"{name}.{ext}"))
                dark = darkframe.path_for(it.raw)       # its dark frame goes along
                if dark:
                    for src, ext in ((dark, "DARK.RAW"), (dark[:-4] + ".TXT", "DARK.TXT")):
                        if os.path.exists(src):
                            shutil.copy2(src, os.path.join(d, f"{name}.{ext}"))
            files.append((f"{name}.RAW", f"{name}.TXT"))
            for name in ("lightfield", "views"):    # decoded + rectified already (the
                cache = os.path.join(it.cache_dir, f"{name}.npz")   # merge just loaded
                if os.path.exists(cache):           # them): ~8 s per frame on open
                    shutil.copy2(cache, os.path.join(d, "cache", f"{name}_f{i}.npz"))
        focusmerge.write_sidecar(os.path.join(d, stem + focusmerge.SIDECAR), frames, files)
        item = self.finalize(d, stem, serial, folder, source="focus merge")
        m = item.meta
        m["kind"] = "raw"
        m["captured"] = ref.meta.get("captured") or m.get("captured")
        offs = [f["offset"] for f in frames]
        lo, hi = focusmerge.SLOPE_RANGE
        m["title"] = f"{ref.stem} focus merge ({len(items)} frames)"
        m["focus_merge"] = {"sources": [os.path.basename(it.path) for it in items],
                            "offsets": offs, "how": [f["how"] for f in frames],
                            "slope_range": [lo + min(offs), hi + max(offs)]}
        item.save_meta()
        say("Rendering the thumbnail…")
        self._render_thumb(item)
        return Item(d)

    def merge_hdr(self, items, progress=None):
        """Merge light fields (an exposure bracket) into a new HDR item."""
        from extralytro import hdr
        say = progress or (lambda *_: None)
        if len(items) < 2:
            raise ValueError("Select at least two light fields (e.g. one photo of a "
                             "bracket: the whole bracket is used).")
        ref = items[0]
        say(f"Loading {len(items)} frames…")
        frames = [hdr.load_bayer(it.raw, it.txt) for it in items]
        rad, ratios, how = hdr.merge(frames, progress=say)
        if min(ratios) > 0.84 and max(ratios) < 1.19:
            raise ValueError("These photos have (nearly) the same exposure, so there's "
                             "nothing to merge. Bracket with a bigger step.")
        serial = ref.meta.get("serial") or "Imported"
        folder = ref.meta.get("cam_folder") or "LOCAL"
        stem = f"{ref.stem}_HDR"
        d = _merged_dir(ref, "_HDR")
        if os.path.exists(d):
            shutil.rmtree(d)
        say("Finding the reference frame's microlens grid…")
        grid = hdr.reference_grid(ref.raw, ref.txt)
        hdr.write_item(d, stem, rad, ref.txt, grid=grid)
        item = self.finalize(d, stem, serial, folder, source="hdr merge")
        m = item.meta
        m["kind"] = "raw"
        m["captured"] = ref.meta.get("captured") or m.get("captured")
        stops = hdr.dynamic_range_gain(ratios)
        m["title"] = f"{ref.stem} HDR ({len(items)} frames, +{stops:.1f} stops)"
        m["hdr"] = {"sources": [os.path.basename(it.path) for it in items],
                    "ev": [round(math.log2(r), 3) for r in ratios],
                    "ratio_source": how, "added_stops": round(stops, 2)}
        item.save_meta()
        say("Decoding the merged light field for the thumbnail…")
        self._render_thumb(item)
        return Item(d)

    def _render_thumb(self, item):
        """Thumbnail from the merged light field itself (also fills the decode
        cache, so the first open in the editor is fast)."""
        try:
            from . import engine
            from extralytro import lfp_meta
            lf = engine.load(item.raw, item.txt, cache_dir=item.cache_dir)
            try:            # held sideways: rotate like the editor does on first open
                rot = int(lfp_meta.capture_info(item.txt).get("rotation") or 0)
            except Exception:      # noqa: BLE001
                rot = 0
            view = engine.View(slope=lf.autofocus()) if getattr(lf, "members", None)                 else engine.View()
            write_thumb(item, lf.render(view, engine.Edits(rotate=rot)))
            item.meta["thumb_v"] = THUMB_VERSION
            item.save_meta()
        except Exception:          # noqa: BLE001 - a missing thumbnail isn't fatal
            pass


REUSE_SEP = "~"
REUSE_TAG = re.compile(r"\d{8}T\d{6}(-\d+)?")


def _merged_dir(ref, suffix):
    """A merge's folder, next to and named after its reference item's own folder
    (not its camera name, which another photo may reuse), so re-merging the same
    bracket replaces only its own earlier merge."""
    return ref.path.rstrip("\\/") + suffix


def _sizes_agree(cap, d):
    """True if `d` has at least one of the capture's files and every one it has
    is the camera's size."""
    seen = False
    for ext, size in cap.files.items():
        p = os.path.join(d, f"{cap.stem}.{ext}")
        if os.path.exists(p):
            if os.path.getsize(p) != size:
                return False
            seen = True
    return seen


def _capture_tag(txt):
    """'20261208T064234' from a .TXT's capture time (UTC), else the time now."""
    try:
        md = json.loads(txt)["master"]["picture"]["frameArray"][0]["frame"]["metadata"]
        z = md["devices"]["clock"]["zuluTime"]
        return dt.datetime.strptime(z[:19], "%Y-%m-%dT%H:%M:%S").strftime("%Y%m%dT%H%M%S")
    except Exception:              # noqa: BLE001 - no or odd .TXT
        return dt.datetime.now().strftime("%Y%m%dT%H%M%S")


def _guess_serial(path):
    for part in reversed(os.path.normpath(path).split(os.sep)):
        if part.startswith("A") and part[1:].isdigit() and len(part) >= 8:
            return part
    return "Imported"


THUMB_VERSION = 3       # bump to regenerate library thumbnails


def camera_preview(item: Item):
    """The camera's own processed picture for this capture, as RGB uint8, or None.

    Preference: the sharpest slice of the camera's refocus stack (.STK, 320 px),
    then the 128 px YUYV thumbnail. NOTE the camera's .JPG is NOT a photo — it is
    the raw 3280x3280 microlens (honeycomb) image — so it is used only as a last
    resort, heavily downscaled.
    """
    import numpy as np
    try:
        if item.file("STK"):
            sl = formats.stk_slices(open(item.file("STK"), "rb").read())
            if sl:
                return sl[formats.sharpest_slice(sl)]
        if item.file("128"):
            return formats.yuyv_to_rgb(open(item.file("128"), "rb").read(), 128)
        if item.stack_files():
            return np.asarray(Image.open(item.stack_files()[0]).convert("RGB"))
        if item.file("JPG"):
            im = Image.open(item.file("JPG"))
            im.draft("RGB", (THUMB * 2, THUMB * 2))
            im = im.convert("RGB")
            im.thumbnail((THUMB, THUMB), Image.BOX)
            return np.asarray(im)
    except Exception:              # noqa: BLE001
        return None
    return None


BEST = 1                # bump when renders look better: previews are made again


def write_thumb(item: Item, img):
    """A display picture (float, as rendered) -> the item's library preview."""
    im = Image.fromarray((np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8))
    im.thumbnail((THUMB, THUMB), Image.LANCZOS)
    p = os.path.join(item.path, "thumb.jpg")
    im.save(p + ".tmp", "JPEG", quality=90)
    os.replace(p + ".tmp", p)
    return p


def mark_best(item: Item):
    """Its preview is our own full-detail picture now, not the camera's."""
    item.meta.update(thumb_v=THUMB_VERSION, thumb_best=BEST)
    item.save_meta()


def wants_best(item: Item):
    return item.kind == "raw" and item.meta.get("thumb_best", 0) < BEST and bool(item.raw and item.txt)


def best_thumb(item: Item, progress=None):
    """Library preview from the 3x render, looking as the photo opens in the editor (up to
    a minute for a photo never opened). What it decodes on the way is only kept for photos
    that have a cache already: a whole library of them would fill the disk. `progress`
    may raise to stop it. Call mark_best() afterwards, where the item is in use."""
    from . import engine, exports
    lf = engine.load(item.raw, item.txt, cache_dir=item.cache_dir if os.path.isdir(item.cache_dir) else None)
    if progress:
        progress(0.2)
    lf.ref = camera_preview(item)
    view, edits = exports.saved_view_edits(item, lf)
    if progress:
        progress(0.3)
    if lf.prepare_live(progress=(lambda p: progress(0.3 + 0.7 * p)) if progress else None):
        return write_thumb(item, lf.render_live(view, edits)[0])
    return write_thumb(item, lf.render(view, edits))


def make_thumb(item: Item):
    a = camera_preview(item)
    if a is None:
        return None
    try:            # the camera's previews are in sensor orientation; turn them
        rot = int(lfp_meta.capture_info(item.txt).get("rotation") or 0)  # like the editor
    except Exception:              # noqa: BLE001
        rot = 0
    if rot:
        a =np.ascontiguousarray(np.rot90(a, -(rot // 90) % 4))
    im = Image.fromarray(a)
    im.thumbnail((THUMB, THUMB), Image.LANCZOS)
    p = os.path.join(item.path, "thumb.jpg")
    im.save(p, quality=90)
    item.meta["thumb_v"] = THUMB_VERSION
    item.save_meta()
    return p


def _read_json(p):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_json(p, d):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, p)
