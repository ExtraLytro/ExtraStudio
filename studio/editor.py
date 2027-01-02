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

from . import ai_dialog, engine, exports, ownai, upscale
from .engine import View, Edits, PRESETS
from .imageview import ImageView
from .workers import run_task

LOCAL, EXTERNAL = "local", "external"    # what enlarges big prints: upscale.py or ownai.py

MEDIUM = "Medium print, about 2000×2000, with AI  (can invent texture)"

HIGH_ISO = 1600         # grainy from here on
DARK = 2.0              # stops a photo has to be brightened by to count as very dark

# (label, scale, AI enlargement on top: 4x, or 2x for MEDIUM). 3x is from the sensor pixels (no AI, extralytro.direct)
UPSCALE_CHOICES = [
    ("Light field 3x  (recommended)", engine.HQ, None),
    ("Big print, about 4000×4000, with AI  (can invent texture)", engine.HQ, "Swin2SR 4x (real-world)"),
    (MEDIUM, engine.HQ, "Swin2SR 4x (real-world)"),
    ("Native", 1, None),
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


def saved_view(saved, lf):
    """The focus and viewpoint a photo was left with. Versions before 0.5 could show an AI
    light field ("enhance": 2 or 4) of fewer views, whose full aperture was 3."""
    v = View.from_dict(saved.get("view"))
    if saved.get("enhance", 1) > 1 and v.aperture >= 3:
        v.aperture = lf.c + 1
    return v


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
    ownAiWanted = Signal()               # picked the external AI before setting it up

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
        self.chk_ai_depth = QCheckBox("Let AI guess it from the picture instead")
        self.chk_ai_depth.setToolTip("Depth Anything v2 makes up smooth, complete shapes by looking at the flat "
                                     "picture; the measured depth only sets their scale. Neat, but not "
                                     "what the camera recorded. Kept with this photo, for its depth exports and "
                                     "for clicks on places the camera couldn't measure.")
        self.chk_ai_depth.toggled.connect(self._ai_depth)
        self.refresh_ai()
        self.b_depth = QPushButton("Compute depth map")
        self.b_depth.clicked.connect(self.compute_depth)
        self.chk_show_depth = QCheckBox("Show depth overlay")
        self.chk_show_depth.toggled.connect(self._toggle_depth)
        self.s_depth_alpha = _slider(0, 1, 0.65, 100)
        self.s_depth_alpha.valueChanged.connect(lambda v: self._toggle_depth(self.chk_show_depth.isChecked()))
        self.lbl_guide = QLabel()
        self.lbl_guide.setWordWrap(True)
        self.lbl_guide.hide()
        f.addRow(self.chk_ai_depth)
        f.addRow(self.b_depth)
        f.addRow(self.lbl_guide)
        f.addRow(self.chk_show_depth)
        f.addRow("Overlay strength", self.s_depth_alpha)
        self.depth_hint = QWidget()
        h = QVBoxLayout(self.depth_hint)
        h.setContentsMargins(0, 6, 0, 6)
        tip = QLabel("The camera couldn't measure much depth here. AI can guess a smoother map from the "
                     "picture, but that isn't measured. It goes into depth exports, and if it fits what was "
                     "measured, it helps when you click on a blank spot to focus.")
        tip.setWordWrap(True)
        self.b_guess = QPushButton("Guess it with AI, for this photo")
        self.b_guess.clicked.connect(self.guess_depth)
        h.addWidget(tip)
        h.addWidget(self.b_guess)
        self.depth_hint.hide()
        f.addRow(self.depth_hint)
        note = QLabel("Depth is measured by the light field: how far things shift between its views. "
                      "The photo helps to tell surfaces apart, but no depth is made up. Grey means "
                      "unsure: too little was measured, or the left, right, top and bottom views disagree. Works best on "
                      "close, textured subjects; things several metres away all look about equally far.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#888")
        f.addRow(note)
        return w

    def refresh_ai(self):
        """Match the controls to whether the AI packages are there (also after the
        packaged app has just added them)."""
        ok = upscale.available()
        self.chk_ai_depth.setEnabled(ok)
        self._show_ai_choice()
        engine.forget_mono()

    def _show_ai_choice(self):
        """Tick the box as the photo was left. Without the AI packages it is measured, but
        its choice is kept for when they are back."""
        self.chk_ai_depth.blockSignals(True)
        self.chk_ai_depth.setChecked(upscale.available() and bool(getattr(self.lf, "ai_depth", False)))
        self.chk_ai_depth.blockSignals(False)

    def _export_panel(self):
        w = QWidget()
        v = QVBoxLayout(w)
        g = QGroupBox("Picture")
        f = QFormLayout(g)
        self.cmb_size = QComboBox()
        for label, *_ in UPSCALE_CHOICES:
            self.cmb_size.addItem(label)
        # the long names mustn't push the explanation below out of the panel
        self.cmb_size.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_size.setMinimumContentsLength(24)
        self.cmb_enlarger = QComboBox()          # big prints only
        self.cmb_enlarger.addItem("Local: built-in AI", LOCAL)
        self.cmb_enlarger.addItem("External AI", EXTERNAL)
        self.cmb_enlarger.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_enlarger.setMinimumContentsLength(24)
        self.cmb_enlarger.setToolTip("Local runs on this computer. External uses an AI upscaler you already "
                                     "have, here or on your network: Settings → External AI…")
        self.cmb_enlarger.setCurrentIndex(max(0, self.cmb_enlarger.findData(
            self.settings.value("export/enlarger", LOCAL))))
        self.cmb_enlarger.currentIndexChanged.connect(
            lambda _: self.settings.setValue("export/enlarger", self.cmb_enlarger.currentData()))
        self.cmb_fmt = QComboBox()
        self.cmb_fmt.addItems(list(exports.IMAGE_FORMATS))
        b = QPushButton("Export picture…")
        b.clicked.connect(self.export_picture)
        f.addRow("Size", self.cmb_size)
        f.addRow("Enlarge with", self.cmb_enlarger)
        self.lbl_online = QLabel()
        self.lbl_online.setWordWrap(True)
        self.lbl_online.setStyleSheet("color:#e09030; font-weight:bold")
        f.addRow(self.lbl_online)
        self.lbl_dark = QLabel("⚠ This photo was taken in very low light. AI may turn its grain into rough "
                               "edges and shapes that weren't there. Light field 3x is the safer choice.")
        self.lbl_dark.setWordWrap(True)
        self.lbl_dark.setStyleSheet("color:#e09030")
        f.addRow(self.lbl_dark)
        self.cmb_enlarger.currentIndexChanged.connect(self.show_enlarger)
        self.export_form = f
        self.cmb_size.currentIndexChanged.connect(self.show_enlarger)
        self.show_enlarger()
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
            if live:
                lf.prepare_live(make=False)     # prepared before: 3x from the start
            return lf
        if item.kind == "stack":
            return FlatSource([Image.open(p).convert("RGB") for p in item.stack_files()])
        src = item.file("JPG") or item.thumb
        return FlatSource([Image.open(src).convert("RGB")])

    def _loaded(self, lf):
        self.lf = lf
        self.depth_hint.hide()
        self.lbl_guide.hide()
        saved = self.item.edits()
        lf.ai_depth = bool(saved.get("ai_depth"))       # each photo keeps its own choice
        self._show_ai_choice()
        if _view_is_users(saved):
            self.view = saved_view(saved, lf)
        else:                                   # first open: auto-focus
            self.view = View(slope=getattr(lf, "auto_slope", None) or 0.0,
                             aperture=lf.c + 1)
        self.edits = Edits.from_saved(saved)
        info = getattr(lf, "info", None) or {}
        if not saved.get("edits") and info.get("rotation"):
            self.edits.rotate = info["rotation"]        # held sideways: auto-rotate
        self._show_info(info)
        self.show_enlarger()                    # its warning is about this photo
        self._sync_controls()
        self._enable(True)
        lf_only = self._is_lf()
        lo, hi = getattr(lf, "slope_range", engine.SLOPE_RANGE)
        self.s_focus.blockSignals(True)
        self.s_focus.setRange(int(round(lo * 200)), int(round(hi * 200)))
        self.s_focus.blockSignals(False)
        merged = getattr(lf, "members", None) is not None
        self.chk_live.setEnabled(lf_only and not merged)
        self.chk_wb.setEnabled(lf_only)
        self.adj["look"].setEnabled(lf_only)
        self.chk_match.setEnabled(lf_only and getattr(lf, "ref", None) is not None)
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
        if not self._prepare_live():            # else when that is done
            self._prepare_guide()

    def _prepare_guide(self):
        """A photo left with the AI's depth map: make it again in the background, for clicks
        on places where nothing was measured."""
        lf = self.lf
        if not (self._is_lf() and lf.ai_depth and upscale.available() and lf._is_one_photo()) \
                or lf.depth is not None:
            return

        def work(progress=None):
            if self.lf is lf:                   # else another photo was opened
                lf.depth_map()
        run_task(work, on_done=lambda _: self._show_guide(), on_error=self.status.emit)

    def _show_guide(self):
        """Say whether clicks go by the AI's map."""
        lf = self.lf
        shown = self._is_lf() and lf.ai_depth and lf.depth is not None and "guess" in lf.depth_source
        self.lbl_guide.setText(
            "Click-to-focus uses this map where the camera couldn't measure." if shown and lf.guide is not None else
            "This map doesn't fit what the camera measured well enough to focus by, so clicks don't use it. "
            "Depth exports do.")
        self.lbl_guide.setVisible(bool(shown))

    # -- live 3x -----------------------------------------------------------
    def _live_wanted(self):
        return str(self.settings.value("view/live3x", True)).lower() in ("true", "1")

    def _live(self):
        """Whether the photo is shown at 3x now."""
        return self._is_lf() and self.lf.live is not None and self.chk_live.isChecked()

    def set_live(self, on):
        self.settings.setValue("view/live3x", bool(on))
        self._prepare_live()
        self._render()

    def _prepare_live(self):
        """Get the photo's 3x detail ready in the background; 1x until then. Returns whether
        there is anything to wait for."""
        lf = self.lf
        if not (self._is_lf() and self.chk_live.isChecked() and lf._is_one_photo()) \
                or lf.live is not None or getattr(lf, "preparing", False):
            return False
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
            self._prepare_guide()

        self.status.emit(f"{self.item.name}: ready. Bringing out the full detail…")
        run_task(work, on_done=done, on_error=self._live_failed, on_progress=self._prog)
        return True

    def _live_failed(self, msg):
        self.progress.setVisible(False)
        self.status.emit("No full detail for this photo: " + msg)

    def _render_exact(self):
        self._exact = True
        self._render()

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
        if info.get("iso") and info["iso"] >= HIGH_ISO:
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
        """Auto-focus: a clear near subject, else the plane with the most centre-weighted detail."""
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
        lf, aif_on, aif = self.lf, self._aif_on, self._aif

        def work(progress=None):
            if aif_on:
                return lf.render_all_in_focus(edits, engine.HQ, lin=aif, progress=progress)
            return lf.render(view, edits, hq=True, progress=progress)

        def done(img):
            self.progress.setVisible(False)
            if self.lf is not lf:
                return                       # another photo was opened meanwhile
            self.canvas.set_image(img)
            self.status.emit(f"High-quality preview {img.shape[1]}×{img.shape[0]}")

        run_task(work, on_done=done, on_error=self.status.emit, on_progress=self._prog)

    # -- depth ------------------------------------------------------------
    def compute_depth(self, then=None):
        lf, use_ai = self.lf, self.chk_ai_depth.isChecked()
        self.status.emit("Computing depth" + (" (first AI run downloads ~100 MB)…" if use_ai else "…"))

        def work(progress=None):
            return lf.depth_map(progress=progress, force=True)

        def done(res):
            self.progress.setVisible(False)
            if self.lf is not lf or lf.depth is None:
                return                       # another photo was opened, or the AI box changed
            self.status.emit(f"Depth map ready ({self.lf.depth_source})")
            self.chk_show_depth.setChecked(True)
            self._toggle_depth(True)
            self.depth_hint.setVisible(self.lf.depth_poor and not use_ai)
            self._show_guide()
            if callable(then):
                then()

        run_task(work, on_done=done, on_error=self.status.emit, on_progress=self._prog)

    def guess_depth(self):
        """The suggestion taken: the AI's guess for this photo."""
        if not upscale.available():
            self._offer_ai("AI depth")
            return
        if not self.chk_ai_depth.isChecked():
            self.chk_ai_depth.setChecked(True)
        self.compute_depth()

    def _ai_depth(self, on):
        """For this photo's exports as well; what was worked out the other way is void."""
        if self._is_lf() and self.lf.ai_depth != on:
            self.lf.ai_depth, self.lf.depth = on, None
            self._save_timer.start()
            self.depth_hint.hide()
            self.lbl_guide.hide()
            self._toggle_depth(False)
            self.chk_show_depth.setChecked(False)

    def _toggle_depth(self, on):
        if on and self.lf is not None and getattr(self.lf, "depth", None) is not None:
            d = exports.depth_picture(*self.lf.depth)
            d = engine.apply_edits_display(d, Edits(rotate=self.edits.rotate, flip=self.edits.flip,
                                                    sharpen=0))
            self.canvas.set_overlay(d, self.s_depth_alpha.value() / 100)
        else:
            self.canvas.set_overlay(None)

    # -- saving ------------------------------------------------------------
    def _save(self):
        if self.item and self.lf is not None:
            d = {"view": self.view.to_dict(), "edits": self.edits.to_dict(), "v": SETTINGS_VERSION}
            if getattr(self.lf, "ai_depth", False):
                d["ai_depth"] = True
            self.item.save_edits(d)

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

    def _offer_ai(self, what="Big print"):
        if ai_dialog.offered():
            self.aiSetupWanted.emit()
        else:
            QMessageBox.information(self, what, "The AI packages aren't installed. Run "
                                    "setup.bat (setup.sh on Linux/macOS) to add them.")

    def show_enlarger(self, *_):
        """The local or external choice, shown only for big prints, and the warning when
        the photo would leave the user's own computers."""
        own = ownai.OwnAi.load(self.settings)
        self.cmb_enlarger.setItemText(self.cmb_enlarger.findData(EXTERNAL), "External: " + (
            own.name() if own.ready() else "not set up yet"))
        big = bool(UPSCALE_CHOICES[self.cmb_size.currentIndex()][2])
        self.export_form.setRowVisible(self.cmb_enlarger, big)
        self.lbl_online.setText(f"⚠ This photo will be sent to {own.place()} and processed by an online "
                                "AI model.")
        self.export_form.setRowVisible(self.lbl_online, big and own.online()
                                       and self.cmb_enlarger.currentData() == EXTERNAL)
        self.export_form.setRowVisible(self.lbl_dark, big and self._dark_and_grainy())

    def _dark_and_grainy(self):
        """A photo AI enlarges badly. Either alone isn't: a grainy one that needed 1.3 stops was fine."""
        iso = (getattr(self.lf, "info", None) or {}).get("iso") or 0
        return self._is_lf() and iso >= HIGH_ISO and self.lf.brightened() > DARK

    def export_picture(self):
        label, up, model = UPSCALE_CHOICES[self.cmb_size.currentIndex()]
        times = 2 if label == MEDIUM else 4
        own = None                       # the external AI, if that is to do the enlarging
        if model and self.cmb_enlarger.currentData() == EXTERNAL:
            own = ownai.OwnAi.load(self.settings)
            if not own.ready():
                self.ownAiWanted.emit()
                return
        if model and not own and not upscale.available():
            self._offer_ai()
            return
        ext = list(exports.IMAGE_FORMATS.values())[self.cmb_fmt.currentIndex()]
        p = self._ask("Export picture", f"{self.cmb_fmt.currentText()}", ext)
        if not p:
            return
        view, edits = self._snap()
        lf, pref = self.lf, self.device_pref
        is_lf = self._is_lf()
        aif_on, aif = self._aif_on, self._aif     # export what the screen shows

        def work(progress=None):
            if aif_on:
                img = lf.render_all_in_focus(edits, up, lin=aif, progress=lambda f: progress(0.4 * f))
            else:
                img = lf.render(view, edits, hq=up > 1, up=up,
                                progress=(lambda f: progress(0.4 * f)) if is_lf else None)
            if own:
                img = upscale.enlarge(img, times, lambda im, by: ownai.upscale(im, own, progress, by))
            elif model:
                progress("AI upscaling (first run downloads the model)…")
                img = upscale.enlarge(img, times, lambda im, by: upscale.ai_upscale(
                    im, model, prefer=pref, progress=lambda f: progress(0.7 + 0.3 * f)))
            return exports.save_image(img, p)

        self._run_export(work, "Exporting picture")

    def export_depth(self):
        p = self._ask("Export depth maps (base name)", "PNG (*.png)", "_depth.png")
        if not p:
            return
        base = p.rsplit("_depth", 1)[0] if "_depth" in p else os.path.splitext(p)[0]
        lf = self.lf
        self._run_export(lambda progress=None: ", ".join(
            exports.save_depth(*lf.depth_map(progress=progress), base)), "Exporting depth")

    def export_depth_jpeg(self):
        p = self._ask("Export JPEG with depth", "JPEG (*.jpg)", "_depth.jpg")
        if not p:
            return
        view, edits = self._snap()
        lf, aif_on = self.lf, self._aif_on

        def work(progress=None):
            d, _ = lf.depth_map(progress=lambda f: progress(0.6 * f))
            aif = lf.render_all_in_focus(edits, engine.HQ)
            img = aif if aif_on else lf.render(view, edits, hq=True)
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
