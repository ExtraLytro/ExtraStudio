"""Editor: refocus, depth of field, viewpoint, adjustments, depth and export."""
from __future__ import annotations
import os

import numpy as np
from PIL import Image
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSlider, QPushButton,
                               QTabWidget, QComboBox, QCheckBox, QFormLayout, QGroupBox,
                               QFileDialog, QMessageBox, QProgressBar, QSplitter, QScrollArea,
                               QGridLayout)

from . import ai_dialog, engine, exports, upscale
from .engine import View, Edits, PRESETS
from .imageview import ImageView
from .workers import run_task

# (label, method, scale, extra image upscaler)
#   "ai"    AI light-field super-resolution (DistgSSR) — real views, keeps refocus
#   "sensor" from the sensor pixels (no AI, extralytro.direct)
UPSCALE_CHOICES = [
    ("Light field 3x  (recommended)", "sensor", engine.HQ, None),
    ("Light field 3x + Swin2SR 2x  (big prints)", "sensor", engine.HQ, "Swin2SR 2x (faithful)"),
    ("AI light field 2x  (from the small views)", "ai", 2, None),
    ("AI light field 4x  (from the small views)", "ai", 4, None),
    ("Native", "sensor", 1, None),
]


SETTINGS_VERSION = 3     # edits.json schema; 2 = auto-focus + stronger sharpening,
                         # 3 = Lytro contrast + automatic white balance


def _view_is_users(saved):
    """True if the saved focus/viewpoint came from the user, not an old default.

    Version-1 files were written on first open with the untouched defaults
    (slope 0, all views, centre viewpoint) — those get auto-focus instead.
    """
    v = saved.get("view")
    if not v:
        return False
    if saved.get("v", 1) >= 2:
        return True
    return not (v.get("slope", 0) == 0 and v.get("u", 0) == 0 and v.get("v", 0) == 0)


class _Left(Exception):
    """The photo a background job was for is no longer open."""


class FlatSource:
    """Stand-in for LightField when only a focal stack or flat image exists."""

    def __init__(self, frames):
        self.frames = [np.asarray(f).astype(np.float32) / 255 for f in frames]
        self.S, self.c, self.depth, self.stack = 1, 0.0, None, None
        self.H, self.W = self.frames[0].shape[:2]

    def _idx(self, slope):
        n = len(self.frames)
        lo, hi = engine.SLOPE_RANGE
        return int(round((slope - lo) / (hi - lo) * (n - 1))) if n > 1 else 0

    def render_linear(self, view, even=False):
        return self.frames[max(0, min(len(self.frames) - 1, self._idx(view.slope)))]

    def develop(self, img, edits=None, seed=0):
        e = edits or Edits()
        x = np.clip(img * (2.0 ** e.exposure), 0, 1)
        return engine.apply_edits_display(x, e, seed)

    def render(self, view, edits=None, hq=False, up=2, progress=None):
        img = self.develop(self.render_linear(view), edits)
        return upscale.lanczos(img, up) if hq and up > 1 else img

    def focus_at(self, y, x, **_):
        if len(self.frames) < 2:
            return 0.0
        win = max(8, self.H // 14)
        sc = [engine._sharpness(f)[max(0, int(y) - win):int(y) + win,
                                    max(0, int(x) - win):int(x) + win].mean() for f in self.frames]
        lo, hi = engine.SLOPE_RANGE
        return lo + (hi - lo) * int(np.argmax(sc)) / (len(self.frames) - 1)


def _slider(lo, hi, val=0, scale=1.0):
    s = QSlider(Qt.Horizontal)
    s.setRange(int(lo * scale), int(hi * scale))
    s.setValue(int(val * scale))
    s._scale = scale
    return s


class Editor(QWidget):
    status = Signal(str)
    thumbChanged = Signal(object)        # the item
    aiSetupWanted = Signal()             # packaged app: the user picked an AI feature

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.item = None
        self.lf = None
        self.view = View()
        self.edits = Edits()
        self._busy = False
        self._pending = False
        self._show_depth = False
        self._aif_on = False                 # showing all-in-focus, not view.slope
        self._aif = None                     # its linear render (None: being built)
        self._exact = False                  # the next render must not be a quick one

        self.canvas = ImageView()
        self.canvas.clicked.connect(self.on_click)
        self.title = QLabel("")
        self.title.setStyleSheet("font-weight:600")
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setMaximumHeight(14)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self.title)
        lv.addWidget(self.canvas, 1)
        hint = QLabel("Click to focus · wheel to zoom · shift-drag to pan · double-click to fit")
        hint.setStyleSheet("color:#888")
        lv.addWidget(hint)
        lv.addWidget(self.progress)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._focus_panel(), "Focus")
        self.tabs.addTab(self._scroll(self._adjust_panel()), "Adjust")
        self.tabs.addTab(self._depth_panel(), "Depth")
        self.info_box = QWidget()
        self.info_form = QFormLayout(self.info_box)
        self.tabs.addTab(self._scroll(self.info_box), "Info")
        self.tabs.addTab(self._scroll(self._export_panel()), "Export")
        self.tabs.setMinimumWidth(330)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 340])
        v = QVBoxLayout(self)
        v.addWidget(split)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._render)
        self._settle = QTimer(self)          # after an adjustment: the exact picture
        self._settle.setSingleShot(True)
        self._settle.setInterval(350)
        self._settle.timeout.connect(self._render_exact)
        self._thumb_timer = QTimer(self)     # the library preview follows, once it's quiet
        self._thumb_timer.setSingleShot(True)
        self._thumb_timer.setInterval(1500)
        self._thumb_timer.timeout.connect(self._thumb_from_screen)
        self._best = None                    # (item, picture) for it
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(600)
        self._save_timer.timeout.connect(self._save)
        self._enable(False)

    @staticmethod
    def _scroll(w):
        sa = QScrollArea()
        sa.setWidget(w)
        sa.setWidgetResizable(True)
        sa.setFrameShape(QScrollArea.NoFrame)
        return sa

    # -- panels ----------------------------------------------------------
    def _focus_panel(self):
        w = QWidget()
        f = QFormLayout(w)
        f.setRowWrapPolicy(QFormLayout.WrapAllRows)
        lo, hi = engine.SLOPE_RANGE
        self.s_focus = _slider(lo, hi, 0, 200)
        self.s_aperture = _slider(0, 4, 4, 20)
        self.s_u = _slider(-3, 3, 0, 20)
        self.s_v = _slider(-3, 3, 0, 20)
        self.s_focus.valueChanged.connect(lambda v: self._set_view(slope=v / 200))
        self.s_aperture.valueChanged.connect(lambda v: self._set_view(aperture=v / 20))
        self.s_u.valueChanged.connect(lambda v: self._set_view(u=-v / 20))
        self.s_v.valueChanged.connect(lambda v: self._set_view(v=v / 20))
        f.addRow("Focus (far ↔ near)", self.s_focus)   # higher slope = nearer
        f.addRow("Aperture (deep ↔ shallow)", self.s_aperture)
        f.addRow("Viewpoint ↕", self.s_u)
        f.addRow("Viewpoint ↔", self.s_v)
        b_reset = QPushButton("Reset focus && viewpoint")
        b_reset.clicked.connect(self.reset_view)
        self.b_cam_focus = QPushButton("Auto-focus")
        self.b_cam_focus.clicked.connect(self.camera_focus)
        self.b_aif = QPushButton("All-in-focus")
        self.b_aif.clicked.connect(self.all_in_focus)
        self.b_hq = QPushButton("Preview in high quality (3x)")
        self.b_hq.clicked.connect(self.preview_hq)
        for b in (b_reset, self.b_cam_focus, self.b_aif, self.b_hq):
            f.addRow(b)
        self.chk_live = QCheckBox("Live 3x: refocus in full detail")
        self.chk_live.setToolTip("Every focus, aperture and viewpoint at the detail of a 3x "
                                 "picture, from the sensor's own pixels (no AI). A photo is "
                                 "prepared once, in the background, which takes some 20 "
                                 "seconds; you can keep working meanwhile.")
        self.chk_live.setChecked(self._live_wanted())
        self.chk_live.toggled.connect(self.set_live)
        f.addRow(self.chk_live)
        self.cmb_enhance = QComboBox()
        self.cmb_enhance.addItems(["Off (native resolution)", "AI 2x",
                                   "AI 4x  (more grain)"])
        self.cmb_enhance.activated.connect(self.set_enhance)
        self.cmb_enhance.setToolTip("Super-resolves every view of the light field with a "
                                    "neural network (DistgSSR), so refocus, viewpoint and depth "
                                    "all work at the higher resolution. Runs on your GPU when "
                                    "possible; the result is cached per photo.")
        f.addRow("Upscale the light field", self.cmb_enhance)
        note = QLabel("A first-generation Lytro photo is about 330×330 pixels, so it looks soft "
                      "when it fills the window. Live 3x and exports bring out more.\n\n"
                      "Light fields keep every focus and viewpoint: nothing here changes "
                      "the original, and settings are saved per photo.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888")
        f.addRow(note)
        return w

    def _adjust_panel(self):
        w = QWidget()
        f = QFormLayout(w)
        f.setRowWrapPolicy(QFormLayout.WrapAllRows)
        self.preset = QComboBox()
        self.preset.addItems(list(PRESETS))
        self.preset.activated.connect(lambda i: self.apply_preset(self.preset.itemText(i)))
        f.addRow("Preset", self.preset)
        self.chk_wb = QCheckBox("Automatic white balance")
        self.chk_wb.setToolTip("Works out the light's colour from the photo. Off: the setting "
                               "the camera saved, which often comes out yellow or green")
        self.chk_wb.setChecked(True)
        self.chk_wb.toggled.connect(lambda b: self._set_edit("auto_wb", b))
        f.addRow(self.chk_wb)
        self.adj = {}
        spec = [("look", "Lytro contrast", 0, 100, 1), ("exposure", "Exposure (EV)", -3, 3, 100), ("temperature", "Temperature", -100, 100, 1),
                ("tint", "Tint", -100, 100, 1), ("contrast", "Contrast", -100, 100, 1),
                ("highlights", "Highlights", -100, 100, 1), ("shadows", "Shadows", -100, 100, 1),
                ("saturation", "Saturation", -100, 100, 1), ("vibrance", "Vibrance", -100, 100, 1),
                ("sharpen", "Sharpen", 0, 100, 1), ("denoise", "Noise reduction", 0, 100, 1),
                ("vignette", "Vignette", -100, 100, 1), ("grain", "Film grain", 0, 100, 1)]
        for key, label, lo, hi, sc in spec:
            s = _slider(lo, hi, getattr(Edits(), key), sc)
            s.valueChanged.connect(lambda v, k=key, sc=sc: self._set_edit(k, v / sc))
            s.setToolTip("Double-click the label to reset")
            self.adj[key] = s
            f.addRow(label, s)
        self.chk_bw = QCheckBox("Black && white")
        self.chk_bw.toggled.connect(lambda b: self._set_edit("bw", b))
        f.addRow(self.chk_bw)
        self.chk_match = QCheckBox("Match the camera's colours")
        self.chk_match.setToolTip("Transfers the tone and colour of the camera's own "
                                  "rendered preview of this photo")
        self.chk_match.toggled.connect(lambda b: self._set_edit("match_jpg", b))
        f.addRow(self.chk_match)
        row = QHBoxLayout()
        for txt, fn in (("⟲ Rotate", lambda: self._set_edit("rotate", (self.edits.rotate - 90) % 360)),
                        ("⟳ Rotate", lambda: self._set_edit("rotate", (self.edits.rotate + 90) % 360)),
                        ("Flip", lambda: self._set_edit("flip", not self.edits.flip))):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            row.addWidget(b)
        f.addRow(row)
        b = QPushButton("Reset adjustments")
        b.clicked.connect(lambda: self.apply_preset("Original"))
        f.addRow(b)
        return w

    def _depth_panel(self):
        w = QWidget()
        f = QFormLayout(w)
        self.chk_ai_depth = QCheckBox("Sharpen with AI (Depth Anything v2)")
        self.refresh_ai()
        self.b_depth = QPushButton("Compute depth map")
        self.b_depth.clicked.connect(self.compute_depth)
        self.chk_show_depth = QCheckBox("Show depth overlay")
        self.chk_show_depth.toggled.connect(self._toggle_depth)
        self.s_depth_alpha = _slider(0, 1, 0.65, 100)
        self.s_depth_alpha.valueChanged.connect(lambda v: self._toggle_depth(self.chk_show_depth.isChecked()))
        f.addRow(self.chk_ai_depth)
        f.addRow(self.b_depth)
        f.addRow(self.chk_show_depth)
        f.addRow("Overlay strength", self.s_depth_alpha)
        note = QLabel("Depth comes from the light field itself (focus and parallax across the "
                      "microlens views). It is most accurate on close, textured subjects; the AI "
                      "option fills in smooth areas and is rescaled to the light field's depth.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888")
        f.addRow(note)
        return w

    def refresh_ai(self):
        """Match the controls to whether the AI packages are there (also after the
        packaged app has just added them)."""
        ok = upscale.available()
        self.chk_ai_depth.setChecked(ok)
        self.chk_ai_depth.setEnabled(ok)
        engine.forget_mono()

    def _export_panel(self):
        w = QWidget()
        v = QVBoxLayout(w)
        g = QGroupBox("Picture")
        f = QFormLayout(g)
        self.cmb_size = QComboBox()
        for label, *_ in UPSCALE_CHOICES:
            self.cmb_size.addItem(label)
        self.cmb_fmt = QComboBox()
        self.cmb_fmt.addItems(list(exports.IMAGE_FORMATS))
        b = QPushButton("Export picture…")
        b.clicked.connect(self.export_picture)
        f.addRow("Size", self.cmb_size)
        f.addRow("Format", self.cmb_fmt)
        f.addRow(b)
        v.addWidget(g)

        g = QGroupBox("Keeps focus / depth")
        grid = QGridLayout(g)
        btns = [("Living picture (HTML)…", self.export_living),
                ("JPEG with depth map…", self.export_depth_jpeg),
                ("Depth maps…", self.export_depth),
                ("Focus sweep (GIF/MP4)…", self.export_sweep),
                ("3D wiggle (GIF/MP4)…", self.export_wiggle),
                ("Stereo pair + anaglyph…", self.export_stereo),
                ("Raw light field (.lfp)…", self.export_lfp),
                ("Full light-field package (.zip)…", self.export_package)]
        self.export_buttons = []
        for i, (t, fn) in enumerate(btns):
            b = QPushButton(t)
            b.clicked.connect(fn)
            grid.addWidget(b, i, 0)
            self.export_buttons.append(b)
        v.addWidget(g)
        v.addStretch(1)
        return w

    # -- state -----------------------------------------------------------
    def _enable(self, on):
        self.tabs.setEnabled(on)

    def _is_lf(self):
        return isinstance(self.lf, engine.LightField)

    @property
    def device_pref(self):
        return self.settings.value("ai/device", "auto")

    def _base(self):
        return getattr(self.lf, "base", None) or self.lf

    def open_item(self, item):
        self._save()
        self._thumb_from_screen()
        self.item = item
        self.lf = None
        self._leave_aif()
        self.canvas.set_image(None)
        self.canvas.set_overlay(None)
        self.canvas.marker = None
        self.canvas.message = "Decoding light field…" if item.kind == "raw" else "Loading…"
        self.canvas.update()
        self.title.setText(f"{item.name}   ·   {item.date[:19].replace('T', ' ')}")
        self._enable(False)
        self.status.emit(f"Opening {item.name}…")
        run_task(self._load, item, self._live_wanted(), on_done=self._loaded, on_error=self._fail,
                 on_progress=self._prog)

    @staticmethod
    def _load(item, live=False, progress=None):
        if item.kind == "raw":
            from .library import camera_preview
            lf = engine.load(item.raw, item.txt, cache_dir=item.cache_dir)
            # the camera's own rendered picture (STK slice) — colour reference;
            # the camera .JPG is the raw honeycomb image, not usable for this
            lf.ref = camera_preview(item)
            try:
                from extralytro import lfp_meta
                lf.info = lfp_meta.capture_info(item.txt)
            except Exception:                   # noqa: BLE001
                lf.info = {}
            saved = item.edits()
            if not _view_is_users(saved):
                lf.auto_slope = lf.autofocus()
            if live and lf.prepare_live(make=False):
                return lf                       # prepared before: 3x from the start
            want = 1 if live else int(saved.get("enhance", 1))
            if want > 1 and getattr(lf, "members", None) is None and os.path.exists(os.path.join(item.cache_dir, f"enhanced_x{want}.npy")):
                en = engine.enhance(lf, want, cache_dir=item.cache_dir)
                en.auto_slope = getattr(lf, "auto_slope", None)
                lf = en
            return lf
        if item.kind == "stack":
            return FlatSource([Image.open(p).convert("RGB") for p in item.stack_files()])
        src = item.file("JPG") or item.thumb
        return FlatSource([Image.open(src).convert("RGB")])

    def _loaded(self, lf):
        self.lf = lf
        saved = self.item.edits()
        if _view_is_users(saved):
            self.view = View.from_dict(saved.get("view"))
        else:                                   # first open: auto-focus
            self.view = View(slope=getattr(lf, "auto_slope", None) or 0.0,
                             aperture=lf.c + 1)
        self.edits = Edits.from_saved(saved)
        info = getattr(lf, "info", None) or {}
        if not saved.get("edits") and info.get("rotation"):
            self.edits.rotate = info["rotation"]        # held sideways: auto-rotate
        self._show_info(info)
        self._sync_controls()
        self._enable(True)
        lf_only = self._is_lf()
        lo, hi = getattr(lf, "slope_range", engine.SLOPE_RANGE)
        self.s_focus.blockSignals(True)
        self.s_focus.setRange(int(round(lo * 200)), int(round(hi * 200)))
        self.s_focus.blockSignals(False)
        merged = getattr(lf, "members", None) is not None
        self.cmb_enhance.setEnabled(lf_only and not merged)
        self.chk_live.setEnabled(lf_only and not merged)
        self.chk_wb.setEnabled(lf_only)
        self.adj["look"].setEnabled(lf_only)
        self.chk_match.setEnabled(lf_only and getattr(lf, "ref", None) is not None)
        self.cmb_enhance.setCurrentIndex({1: 0, 2: 1, 4: 2}.get(getattr(lf, "enhanced_scale", 1), 0))
        for wdg in (self.s_aperture, self.s_u, self.s_v, self.b_aif, self.b_hq,
                    self.b_depth, self.b_cam_focus):
            wdg.setEnabled(lf_only)
        for b in self.export_buttons:
            b.setEnabled(lf_only)
        self.progress.setVisible(False)
        self.status.emit(f"{self.item.name}: "
                         + ("light field ready — click anything to focus on it" if lf_only
                            else "focal stack / flat image (limited editing)"))
        self._render()
        if lf_only and not merged and getattr(lf, "enhanced_scale", 1) == 1                 and self._auto_enhance_wanted():
            self.cmb_enhance.setCurrentIndex(1)
            self.set_enhance(1)
        self._prepare_live()

    # -- live 3x -----------------------------------------------------------
    def _live_wanted(self):
        return str(self.settings.value("view/live3x", True)).lower() in ("true", "1")

    def _live(self):
        """Whether the photo is shown at 3x now."""
        return self._is_lf() and self.lf.live is not None and self.chk_live.isChecked()

    def set_live(self, on):
        self.settings.setValue("view/live3x", bool(on))
        if on and self._is_lf() and getattr(self.lf, "enhanced_scale", 1) > 1:
            self.cmb_enhance.setCurrentIndex(0)
            self.set_enhance(0)
        self._prepare_live()
        self._render()

    def _prepare_live(self):
        """Get the photo's 3x detail ready in the background; 1x until then."""
        lf = self.lf
        if not (self._is_lf() and self.chk_live.isChecked() and lf._is_one_photo()) \
                or lf.live is not None or getattr(lf, "preparing", False):
            return
        lf.preparing = True

        def work(progress=None):
            def step(p):
                if self.lf is not lf:            # another photo was opened: stop here
                    raise _Left
                progress(p)
            try:
                return lf.prepare_live(progress=step)
            except _Left:
                return False
            finally:
                lf.preparing = False

        def done(ready):
            if self.lf is not lf:
                return
            self.progress.setVisible(False)
            if ready:
                self.status.emit(f"{self.item.name}: full detail ready")
                self._render_exact()

        self.status.emit(f"{self.item.name}: ready. Bringing out the full detail…")
        run_task(work, on_done=done, on_error=self._live_failed, on_progress=self._prog)

    def _live_failed(self, msg):
        self.progress.setVisible(False)
        self.status.emit("No full detail for this photo: " + msg)

    def _render_exact(self):
        self._exact = True
        self._render()

    def _auto_enhance_wanted(self):
        """Auto AI-upscale on open: on by default when a GPU is available."""
        if self.chk_live.isChecked():
            return False
        v = self.settings.value("ai/auto_enhance")
        if v is not None:
            return str(v).lower() in ("true", "1")
        try:
            from extralytro import superres
            from extralytro.device import get_device, is_cpu
            return superres.available() and not is_cpu(get_device(self.device_pref))
        except Exception:                   # noqa: BLE001
            return False

    def _show_info(self, info):
        from extralytro import lfp_meta
        while self.info_form.rowCount():
            self.info_form.removeRow(0)
        rows = lfp_meta.describe(info) if info else []
        if not rows:
            self.info_form.addRow(QLabel("No capture details for this photo."))
        for k, v in rows:
            lab = QLabel(v)
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.info_form.addRow(k + ":", lab)
        if info.get("iso") and info["iso"] >= 1600:
            tip = QLabel("High ISO: expect grain. The \"Clean (low light)\" preset helps; "
                         "for future shots, more light or a steadier camera lets it use a "
                         "lower ISO.")
            tip.setWordWrap(True)
            tip.setStyleSheet("color:#c9a227")
            self.info_form.addRow(tip)

    def _fail(self, msg):
        self.progress.setVisible(False)
        self.canvas.message = "Could not open: " + msg
        self.canvas.update()
        self.status.emit(msg)

    def _prog(self, p):
        if isinstance(p, (int, float)):
            self.progress.setVisible(True)
            self.progress.setValue(int(p * 100))
        else:
            self.status.emit(str(p))

    def _sync_controls(self):
        widgets = [self.s_focus, self.s_aperture, self.s_u, self.s_v, self.chk_bw, *self.adj.values()]
        widgets += [self.chk_match, self.chk_wb]
        for wdg in widgets:
            wdg.blockSignals(True)
        self.s_focus.setValue(int(self.view.slope * 200))
        self.s_aperture.setValue(int(min(self.view.aperture, 4) * 20))
        self.s_u.setValue(int(-self.view.u * 20))
        self.s_v.setValue(int(self.view.v * 20))
        for k, s in self.adj.items():
            s.setValue(int(round(getattr(self.edits, k) * s._scale)))
        self.chk_bw.setChecked(self.edits.bw)
        self.chk_match.setChecked(self.edits.match_jpg)
        self.chk_wb.setChecked(self.edits.auto_wb)
        for wdg in widgets:
            wdg.blockSignals(False)

    def _set_view(self, **k):
        self._leave_aif()
        for a, b in k.items():
            setattr(self.view, a, b)
        self._request()

    def _set_edit(self, key, val):
        setattr(self.edits, key, val)
        self._request()

    def apply_preset(self, name):
        self.edits = Edits.from_dict({**Edits().to_dict(), **PRESETS.get(name, {}),
                                      "rotate": self.edits.rotate, "flip": self.edits.flip})
        self._sync_controls()
        self._request()

    def reset_view(self):
        if self.lf:
            self._leave_aif()
            self.view = View(aperture=self.lf.c + 1)
            self._sync_controls()
            self._request()

    def camera_focus(self):
        """Auto-focus: the plane with the most centre-weighted detail."""
        lf = self.lf
        self.status.emit("Auto-focusing…")
        run_task(lambda progress=None: lf.autofocus(), on_done=self._focused,
                 on_error=self.status.emit)

    # -- rendering -------------------------------------------------------
    def _request(self):
        if self.lf is None:
            return
        self._save_timer.start()
        self._timer.start()

    def _render(self):
        if self.lf is None:
            return
        if self._busy:
            self._pending = True
            return
        self._busy = True
        view = View(**self.view.to_dict())
        edits = Edits.from_dict(self.edits.to_dict())
        lf, aif = self.lf, self._aif
        live, exact, self._exact = self._live(), self._exact, False

        def work(progress=None):
            if live:
                return lf, *lf.render_live(None if aif is not None else view, edits, exact), True
            return lf, lf.render(view, edits) if aif is None else lf.render_all_in_focus(edits, lin=aif), True, False

        run_task(work, on_done=self._rendered, on_error=self._render_err)

    def _rendered(self, res):
        lf, img, exact, best = res
        self._busy = False
        if lf is not self.lf:                # of the photo open before this one
            self._pending = False
            self._render()
            return
        self.canvas.set_image(img)
        if not exact:
            self._settle.start()
        elif best:
            self._best = (self.item, img)
            self._thumb_timer.start()
        if self.item is not None and self.item.thumb is None:
            self._save_thumb(img)
        if self._pending:
            self._pending = False
            self._render()

    def _save_thumb(self, img):
        """Photos without a camera preview (e.g. from .lfp files) get their library
        thumbnail from the first render."""
        from .library import THUMB_VERSION, write_thumb
        try:
            write_thumb(self.item, img)
            self.item.meta["thumb_v"] = THUMB_VERSION
            self.item.save_meta()
            self.thumbChanged.emit(self.item)
        except OSError:
            pass

    def _thumb_from_screen(self):
        """The library shows the photo as it looks here, in full detail."""
        from .library import mark_best, write_thumb
        (item, img), self._best = self._best or (None, None), None
        self._thumb_timer.stop()
        if item is None:
            return
        try:
            write_thumb(item, img)
            mark_best(item)
            self.thumbChanged.emit(item)
        except OSError:
            pass

    def _render_err(self, msg):
        self._busy = False
        self.status.emit("Render error: " + msg)

    def on_click(self, nx, ny):
        if self.lf is None:
            return
        H, W = (self.lf.H, self.lf.W)
        # undo display rotation/flip to get light-field coordinates
        x, y = nx, ny
        r = self.edits.rotate % 360
        if r == 90:
            x, y = y, 1 - x
        elif r == 180:
            x, y = 1 - x, 1 - y
        elif r == 270:
            x, y = 1 - y, x
        if self.edits.flip:
            x = 1 - x
        run_task(lambda progress=None: self.lf.focus_at(y * H, x * W),
                 on_done=self._focused, on_error=self.status.emit)

    def _focused(self, slope):
        self._leave_aif()
        self.view.slope = slope
        self._sync_controls()
        self._request()
        self.status.emit(f"Focused (focus {slope:+.2f})")

    def all_in_focus(self):
        """Show everything sharp until the user changes focus or viewpoint. Colour
        adjustments and picture exports keep it."""
        lf = self.lf
        if self._live():
            self._aif_on, self._aif = True, lf.live.plain
            self.status.emit("All-in-focus (click or move Focus to return)")
            self._request()
            return
        self.status.emit("Building all-in-focus image…")
        self._aif_on, self._aif = True, None

        def done(lin):
            self.progress.setVisible(False)
            if self.lf is not lf or not self._aif_on:
                return                       # another photo, or focus moved meanwhile
            self._aif = lin
            self.status.emit("All-in-focus (click or move Focus to return)")
            self._render()

        def err(msg):
            self.progress.setVisible(False)
            if self.lf is lf:
                self._leave_aif()
            self.status.emit(msg)

        run_task(lambda progress=None: lf.all_in_focus_linear(progress=progress),
                 on_done=done, on_error=err, on_progress=self._prog)

    def _leave_aif(self):
        self._aif_on, self._aif = False, None

    def preview_hq(self):
        self.status.emit("Rendering light-field super-resolution…")
        view, edits = View(**self.view.to_dict()), Edits.from_dict(self.edits.to_dict())
        lf, base, aif_on, aif = self.lf, self._base(), self._aif_on, self._aif

        def work(progress=None):
            if aif_on:
                return base.render_all_in_focus(edits, engine.HQ, lin=aif if base is lf else None,
                                                progress=progress)
            return base.render(view, edits, hq=True, progress=progress)

        def done(img):
            self.progress.setVisible(False)
            if self.lf is not lf:
                return                       # another photo was opened meanwhile
            self.canvas.set_image(img)
            self.status.emit(f"High-quality preview {img.shape[1]}×{img.shape[0]}")

        run_task(work, on_done=done, on_error=self.status.emit, on_progress=self._prog)

    # -- depth ------------------------------------------------------------
    def compute_depth(self, then=None):
        use_ai = self.chk_ai_depth.isChecked()
        self.status.emit("Computing depth" + (" (first AI run downloads ~100 MB)…" if use_ai else "…"))

        def work(progress=None):
            return self.lf.depth_map(mono="auto" if use_ai else None, progress=progress,
                                     force=True)

        def done(res):
            self.progress.setVisible(False)
            self.status.emit(f"Depth map ready ({self.lf.depth_source})")
            self.chk_show_depth.setChecked(True)
            self._toggle_depth(True)
            if callable(then):
                then()

        run_task(work, on_done=done, on_error=self.status.emit, on_progress=self._prog)

    def _toggle_depth(self, on):
        if on and self.lf is not None and getattr(self.lf, "depth", None) is not None:
            d = exports.colorize_depth(exports.normalize_depth(self.lf.depth[0]))
            d = engine.apply_edits_display(d, Edits(rotate=self.edits.rotate, flip=self.edits.flip,
                                                    sharpen=0))
            self.canvas.set_overlay(d, self.s_depth_alpha.value() / 100)
        else:
            self.canvas.set_overlay(None)

    # -- saving ------------------------------------------------------------
    def _save(self):
        if self.item and self.lf is not None:
            self.item.save_edits({"view": self.view.to_dict(), "edits": self.edits.to_dict(),
                                  "enhance": getattr(self.lf, "enhanced_scale", 1),
                                  "v": SETTINGS_VERSION})

    # -- AI light-field upscaling -------------------------------------------
    def set_enhance(self, idx):
        scale = {0: 1, 1: 2, 2: 4}[idx]
        base = self._base()
        if scale == 1:
            self.lf = base
            self._after_swap("Showing the native light field")
            return
        from extralytro import superres
        if not superres.available():
            self.cmb_enhance.setCurrentIndex(0)
            if ai_dialog.offered():
                self.aiSetupWanted.emit()
            else:
                QMessageBox.information(self, "AI upscaling", "The AI packages aren't "
                                        "installed. Run setup.bat (setup.sh on Linux/macOS) "
                                        "to add them.")
            return
        self.cmb_enhance.setEnabled(False)
        item, pref = self.item, self.device_pref

        def work(progress=None):
            return engine.enhance(base, scale, prefer=pref, cache_dir=item.cache_dir,
                                  progress=progress)

        def done(lf):
            self.cmb_enhance.setEnabled(True)
            self.progress.setVisible(False)
            if self.item is item:
                self.lf = lf
                self._after_swap(f"AI light field x{scale} ready — refocus and viewpoint "
                                 f"now work at {lf.W}×{lf.H}")

        def err(m):
            self.cmb_enhance.setEnabled(True)
            self.cmb_enhance.setCurrentIndex(0)
            self.progress.setVisible(False)
            QMessageBox.warning(self, "AI upscaling", m)

        run_task(work, on_done=done, on_error=err, on_progress=self._prog)

    def _after_swap(self, msg):
        self.view.aperture = min(self.view.aperture, self.lf.c + 1)
        self.view.u = float(np.clip(self.view.u, -self.lf.c, self.lf.c))
        self.view.v = float(np.clip(self.view.v, -self.lf.c, self.lf.c))
        self._sync_controls()
        self._toggle_depth(False)
        self._save()
        self.status.emit(msg)
        if self._aif_on:                     # rebuild it at the new resolution
            self.all_in_focus()
        else:
            self._render()
        self._prepare_live()

    # -- exports -----------------------------------------------------------
    def _ask(self, title, filt, suffix):
        base = os.path.join(self.settings.value("export/dir", os.path.expanduser("~")),
                            f"{self.item.stem or 'lytro'}{suffix}")
        p, _ = QFileDialog.getSaveFileName(self, title, base, filt)
        if p:
            self.settings.setValue("export/dir", os.path.dirname(p))
        return p

    def _run_export(self, fn, label):
        self.status.emit(label + "…")
        run_task(fn, on_done=lambda r: (self.progress.setVisible(False),
                                        self.status.emit(f"Exported → {r}")),
                 on_error=lambda m: (self.progress.setVisible(False),
                                     QMessageBox.warning(self, "Export", m)),
                 on_progress=self._prog)

    def _snap(self):
        return View(**self.view.to_dict()), Edits.from_dict(self.edits.to_dict())

    def export_picture(self):
        ext = list(exports.IMAGE_FORMATS.values())[self.cmb_fmt.currentIndex()]
        p = self._ask("Export picture", f"{self.cmb_fmt.currentText()}", ext)
        if not p:
            return
        _, method, up, model = UPSCALE_CHOICES[self.cmb_size.currentIndex()]
        view, edits = self._snap()
        lf, base, item, pref = self.lf, self._base(), self.item, self.device_pref
        is_lf = self._is_lf()
        aif_on, aif = self._aif_on, self._aif     # export what the screen shows

        def work(progress=None):
            if not is_lf:
                img = lf.render(view, edits, hq=up > 1, up=up)
            elif method == "ai":
                src = lf if getattr(lf, "enhanced_scale", 1) == up else \
                    engine.enhance(base, up, prefer=pref, cache_dir=item.cache_dir,
                                   progress=lambda f: progress(0.7 * f) if isinstance(f, float) else progress(f))
                img = src.render_all_in_focus(edits, lin=aif if src is lf else None) \
                    if aif_on else src.render(view, edits)
            elif aif_on:
                img = base.render_all_in_focus(edits, up, lin=aif if base is lf else None,
                                               progress=lambda f: progress(0.4 * f))
            else:
                img = base.render(view, edits, hq=up > 1, up=up,
                                  progress=lambda f: progress(0.4 * f))
            if model:
                progress("AI upscaling (first run downloads the model)…")
                img = upscale.ai_upscale(img, model, prefer=pref,
                                         progress=lambda f: progress(0.7 + 0.3 * f))
            return exports.save_image(img, p)

        self._run_export(work, "Exporting picture")

    def export_depth(self):
        p = self._ask("Export depth maps (base name)", "PNG (*.png)", "_depth.png")
        if not p:
            return
        base = p.rsplit("_depth", 1)[0] if "_depth" in p else os.path.splitext(p)[0]
        lf = self.lf
        self._run_export(lambda progress=None: ", ".join(
            exports.save_depth(lf.depth_map(progress=progress)[0], base)), "Exporting depth")

    def export_depth_jpeg(self):
        p = self._ask("Export JPEG with depth", "JPEG (*.jpg)", "_depth.jpg")
        if not p:
            return
        view, edits = self._snap()
        lf, base, aif_on = self.lf, self._base(), self._aif_on

        def work(progress=None):
            d, _ = lf.depth_map(progress=lambda f: progress(0.6 * f))
            aif = base.render_all_in_focus(edits, engine.HQ)
            img = aif if aif_on else base.render(view, edits, hq=True)
            return exports.save_depth_jpeg(img, d, p, aif=aif)

        self._run_export(work, "Exporting depth JPEG")

    def export_living(self):
        p = self._ask("Export living picture", "Web page (*.html)", ".html")
        if not p:
            return
        _, edits = self._snap()
        lf, name = self.lf, self.item.name
        self._run_export(lambda progress=None: exports.living_picture(
            lf, edits, p, title=name, progress=progress), "Exporting living picture")

    def _anim_path(self, title, suffix):
        return self._ask(title, "GIF (*.gif);;MP4 video (*.mp4)", suffix)

    def export_sweep(self):
        p = self._anim_path("Export focus sweep", "_focus.gif")
        if not p:
            return
        view, edits = self._snap()
        lf = self.lf
        self._run_export(lambda progress=None: exports.save_animation(
            exports.focus_sweep_frames(lf, edits, aperture=view.aperture, progress=progress), p),
            "Exporting focus sweep")

    def export_wiggle(self):
        p = self._anim_path("Export 3D wiggle", "_wiggle.gif")
        if not p:
            return
        view, edits = self._snap()
        lf = self.lf
        self._run_export(lambda progress=None: exports.save_animation(
            exports.wiggle_frames(lf, edits, view.slope, progress=progress), p, fps=15),
            "Exporting wiggle")

    def export_stereo(self):
        p = self._ask("Export stereo (base name)", "JPEG (*.jpg)", "_stereo.jpg")
        if not p:
            return
        base = os.path.splitext(p)[0].replace("_stereo", "")
        view, edits = self._snap()
        lf = self.lf
        self._run_export(lambda progress=None: ", ".join(
            exports.save_stereo(*exports.stereo_pair(lf, edits, view.slope, progress=progress), base)),
            "Exporting stereo")

    def export_lfp(self):
        p = self._ask("Export raw light field", "Lytro light field (*.lfp)", ".lfp")
        if not p:
            return
        item = self.item
        self._run_export(lambda progress=None: exports.save_lfp(item, p), "Writing .lfp")

    def export_package(self):
        p = self._ask("Export light-field package", "Zip (*.zip)", "_lightfield.zip")
        if not p:
            return
        view, edits = self._snap()
        lf, item = self.lf, self.item
        self._run_export(lambda progress=None: exports.save_package(lf, item, edits, view, p,
                                                                    progress=progress),
                         "Writing light-field package")
