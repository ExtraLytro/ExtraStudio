"""Offline tests for the editor widget (no display needed).

    .venv/Scripts/python tests/test_editor.py
"""
import os
import sys
import tempfile
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from studio import editor, exports  # noqa: E402
from studio.engine import HQ, Edits, View  # noqa: E402
from test_studio import _synthetic_lf  # noqa: E402

APP = QApplication.instance() or QApplication([])


class _Settings(dict):
    def value(self, key, default=None):
        return self.get(key, default)

    setValue = dict.__setitem__


def _now(fn, *a, on_done=None, on_error=None, on_progress=None):
    """run_task, but finished before it returns."""
    on_done(fn(*a, progress=on_progress or (lambda p: None)))


def _editor():
    editor.run_task = _now
    ed = editor.Editor(_Settings())
    ed.lf = _synthetic_lf()
    ed.item = SimpleNamespace(thumb="x", stem="t", name="t", cache_dir=None,
                              save_edits=lambda e: None)
    ed.view = View(slope=-1.5, aperture=ed.lf.c + 1)
    ed.cmb_fmt.setCurrentIndex(list(exports.IMAGE_FORMATS.values()).index(".png"))
    return ed


def _export(ed, scale):
    ed.cmb_size.setCurrentIndex(next(i for i, (_, up, x) in enumerate(editor.UPSCALE_CHOICES)
                                     if (up, x) == (scale, None)))
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "out.png")
        ed._ask = lambda *a: p
        ed.export_picture()
        return np.asarray(Image.open(p)).astype(int)


def _close(a, b):
    return a.shape == b.shape and np.abs(a - b).max() <= 1


def test_the_best_picture_is_the_default_size():
    """The 3x render from the sensor beat the AI ones on 8 of 8 photos."""
    ed = _editor()
    assert editor.UPSCALE_CHOICES[ed.cmb_size.currentIndex()][1:] == (HQ, None)
    big = next(c for c in editor.UPSCALE_CHOICES if c[2])
    assert big[1] == HQ and "AI" in big[0] and "invent" in big[0]


def test_export_keeps_all_in_focus():
    ed = _editor()
    plain = _export(ed, 1)
    ed.all_in_focus()
    aif = exports.to8(ed.lf.render_all_in_focus(ed.edits)).astype(int)
    assert not _close(aif, plain)                # the two pictures really differ
    assert _close(_export(ed, 1), aif)
    big = _export(ed, HQ)
    assert big.shape[:2] == (HQ * ed.lf.H, HQ * ed.lf.W)
    assert _close(big, exports.to8(ed.lf.render_all_in_focus(ed.edits, HQ)).astype(int))


def test_adjustments_keep_all_in_focus_and_focus_leaves_it():
    ed = _editor()
    shown = []
    ed.canvas.set_image = shown.append
    ed.all_in_focus()
    ed._set_edit("exposure", 0.5)
    ed._render()
    assert np.allclose(shown[-1], ed.lf.render_all_in_focus(ed.edits))
    ed.preview_hq()                              # keeps it too, at 3x
    assert ed._aif_on and np.allclose(shown[-1], ed.lf.render_all_in_focus(ed.edits, HQ))
    for leave in (lambda: ed._set_view(slope=1.0), lambda: ed._focused(1.0), ed.reset_view):
        ed.all_in_focus()
        assert ed._aif_on
        leave()
        assert not ed._aif_on and ed._aif is None
        ed._render()
        assert np.allclose(shown[-1], ed.lf.render(ed.view, ed.edits))


def test_late_all_in_focus_result_is_dropped():
    """Focus moved while it was being built: the new focus must win."""
    ed = _editor()
    waiting = []
    editor.run_task = lambda fn, *a, **k: waiting.append((fn, k["on_done"]))
    ed.all_in_focus()
    ed._set_view(slope=1.0)
    fn, done = waiting[0]
    done(fn())
    assert ed._aif is None and not ed._aif_on


def test_colour_controls_reach_the_edits():
    ed = _editor()
    ed.chk_wb.setChecked(False)
    ed.adj["look"].setValue(40)
    assert not ed.edits.auto_wb and ed.edits.look == 40
    ed.apply_preset("Original")
    assert ed.chk_wb.isChecked() and ed.adj["look"].value() == 100


def test_photos_adjusted_before_the_new_colours_keep_their_look():
    old = {"v": 2, "edits": {"contrast": 20.0, "rotate": 90}}
    e = Edits.from_saved(old)
    assert (e.look, e.auto_wb, e.contrast, e.rotate) == (0.0, False, 20.0, 90)
    e = Edits.from_saved({"v": 2, "edits": {"rotate": 90, "sharpen": 70.0}})     # colours untouched
    assert (e.look, e.auto_wb, e.sharpen) == (100.0, True, 70.0)
    assert Edits.from_saved({**old, "v": editor.SETTINGS_VERSION}).look == 100.0


def _with_live(ed):
    """The editor's photo, as if its 3x detail had just been made."""
    from studio.live import Live

    def prepare(progress=None, make=True):
        if make and ed.lf.live is None:
            aif = ed.lf.all_in_focus_linear()
            big = exports.engine.direct.enlarge(aif, 3)
            ed.lf.live = Live(aif, big, np.ones(big.shape[:2], np.float32), ed.lf.dff[0])
        return ed.lf.live is not None
    ed.lf.prepare_live = prepare
    return ed


def test_live_3x_takes_over_when_ready():
    ed = _editor()
    _with_live(ed)
    shown = []
    ed.canvas.set_image = shown.append
    ed._render()
    assert shown[-1].shape[0] == ed.lf.H
    ed._prepare_live()
    assert shown[-1].shape[0] == ed.lf.H * HQ
    ed._set_edit("exposure", 0.5)                # quick first, then the exact one
    ed._render()
    assert ed._settle.isActive()
    ed._render_exact()
    want = ed.lf.render_live(ed.view, ed.edits)[0]
    assert np.allclose(shown[-1], want)
    ed.all_in_focus()
    ed._render()
    assert np.allclose(shown[-1], ed.lf.render_live(None, ed.edits)[0])
    ed.chk_live.setChecked(False)
    assert shown[-1].shape[0] == ed.lf.H and ed.settings["view/live3x"] is False


def test_live_3x_stops_when_the_photo_is_left():
    ed = _editor()
    old = ed.lf

    def prepare(progress=None, make=True):
        ed.lf = None                            # the user opens another one meanwhile
        progress(0.5)
        raise AssertionError("went on")
    old.prepare_live = prepare
    ed._prepare_live()
    assert not old.preparing and old.live is None


def test_late_picture_of_another_photo_is_not_shown():
    ed = _editor()
    shown = []
    ed.canvas.set_image = shown.append
    ed._rendered((_synthetic_lf(), np.zeros((9, 9, 3), np.float32), True, True))
    assert len(shown) == 1 and shown[0].shape[0] == ed.lf.H


def _library_item(folder, name="p"):
    from studio.library import Item
    os.makedirs(os.path.join(folder, name), exist_ok=True)
    it = Item(os.path.join(folder, name))
    for ext in ("RAW", "TXT"):
        open(os.path.join(it.path, f"IMG.{ext}"), "wb").write(b"{}")
    it.meta = {"kind": "raw", "stem": "IMG", "thumb_v": 3}
    it.save_meta()
    return it


def test_library_preview_follows_the_screen():
    ed = _with_live(_editor())
    told = []
    ed.thumbChanged.connect(told.append)
    with tempfile.TemporaryDirectory() as d:
        ed.item = _library_item(d)
        ed._save_thumb = lambda img: None
        ed._render()
        assert ed._best is None                 # 1x: not better than what is there
        ed._prepare_live()
        ed._thumb_from_screen()
        assert told == [ed.item] and ed.item.meta["thumb_best"] and ed._best is None
        with Image.open(ed.item.thumb) as im:
            assert im.size == (ed.lf.W * HQ, ed.lf.H * HQ)      # up to library.THUMB
        ed._thumb_from_screen()
        assert len(told) == 1


def test_library_makes_better_previews_while_shown():
    from PySide6.QtWidgets import QWidget
    from studio import library, library_tab
    made = []

    def best(item, progress=None):
        progress(0.5)
        if item.path.endswith("b"):
            raise ValueError("broken")
        made.append(item.path)
        return library.write_thumb(item, np.zeros((990, 990, 3), np.float32))

    was = library.best_thumb
    library_tab.run_task = lambda fn, on_done=None, on_error=None: _try(fn, on_done, on_error)
    with tempfile.TemporaryDirectory() as d:
        lib = library.Library(d)
        for n in "abc":
            _library_item(os.path.join(d, "x"), n)
        tab = library_tab.LibraryTab(lib, _Settings())
        try:
            library.best_thumb = best
            tab._better_preview()
            assert not made                     # not on the screen
            tab.show()
            for _ in range(5):
                tab._better_preview()
            assert sorted(os.path.basename(p) for p in made) == ["a", "c"] and len(tab._failed) == 1
            assert sum(library.wants_best(i) for i in lib.items()) == 1
            tab.set_previews(False)
            tab._failed.clear()
            tab._better_preview()
            assert not tab._failed
            tab.set_previews(True)
            library.best_thumb = lambda item, progress=None: (QWidget.hide(tab), progress(0.5), made.append("on"))
            tab._better_preview()
            assert "on" not in made and tab._making is None     # left the library: stopped
        finally:
            library.best_thumb = was
            tab.close()


def _try(fn, on_done, on_error):
    try:
        res = fn(progress=lambda p: None)
    except Exception as e:                      # noqa: BLE001
        return on_error(str(e))
    on_done(res)


def test_big_print_needs_ai_and_says_so():
    """It must not quietly save a plain enlargement instead."""
    from studio import ai_dialog, upscale
    ed, asked, used = _editor(), [], []
    i = next(i for i, c in enumerate(editor.UPSCALE_CHOICES) if c[2])
    assert editor.UPSCALE_CHOICES[i][2] in upscale.MODELS
    ed.cmb_size.setCurrentIndex(i)
    was = upscale.available, upscale.ai_upscale, ai_dialog.offered
    ed.aiSetupWanted.connect(lambda: asked.append(1))
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "big.png")
        ed._ask = lambda *a: p
        try:
            ai_dialog.offered = lambda: True
            upscale.available = lambda: False
            ed.export_picture()
            assert asked and not os.path.exists(p)
            upscale.available = lambda: True
            upscale.ai_upscale = lambda img, model, **k: used.append((img.shape, model)) or img
            ed.export_picture()
            assert used == [((ed.lf.H * 2, ed.lf.W * 2, 3), editor.UPSCALE_CHOICES[i][2])]      # 2/3 of 3x
            assert Image.open(p).size == (ed.lf.W * HQ * 4, ed.lf.H * HQ * 4)
        finally:
            upscale.available, upscale.ai_upscale, ai_dialog.offered = was


def test_very_dark_photos_get_a_warning():
    """Grainy and much brightened: AI makes the grain worse. Either alone is fine."""
    ed = _editor()
    big = next(i for i, c in enumerate(editor.UPSCALE_CHOICES) if c[2])
    for iso, exposure, size, warns in ((3200, 30, big, True), (3200, 30, 0, False), (3200, 1, big, False),
                                       (200, 30, big, False), (None, 30, big, False)):
        ed.lf.info, ed.lf.exposure = {"iso": iso}, exposure
        ed.cmb_size.setCurrentIndex(size)
        ed.show_enlarger()
        assert ed.lbl_dark.isHidden() != warns, (iso, exposure, size, ed.lf.brightened())


def test_prints_have_their_promised_size():
    from studio import upscale
    img, asked = np.random.default_rng(0).random((50, 31, 3)).astype(np.float32), []

    def ai(im, by):
        asked.append((im.shape[:2], by))
        return upscale.resize(im, im.shape[1] * by, im.shape[0] * by)
    assert upscale.enlarge(img, 4, ai).shape == (200, 124, 3) and upscale.enlarge(img, 2, ai).shape == (100, 62, 3)
    assert asked == [((33, 21), 4), ((33, 21), 3)]
    flat = upscale.enlarge(np.full((30, 30, 3), 0.4, np.float32), 4, ai)
    assert np.abs(flat - 0.4).max() < 1e-4


def test_photos_left_in_the_old_ai_view():
    """Its full aperture was 3, of fewer views; and its big files are no use any more."""
    lf = SimpleNamespace(c=3.0)
    view = {"slope": 0.2, "aperture": 3.0, "u": 1.0, "v": 0.0}
    got = editor.saved_view({"view": view, "enhance": 2, "v": 3}, lf)
    assert (got.slope, got.aperture, got.u) == (0.2, 4.0, 1.0)
    assert editor.saved_view({"view": {**view, "aperture": 1.0}, "enhance": 2}, lf).aperture == 1.0
    assert editor.saved_view({"view": view}, lf).aperture == 3.0
    with tempfile.TemporaryDirectory() as d:
        for n in ("enhanced_x2.npy", "enhanced_x4.npy", "other.npy"):
            open(os.path.join(d, n), "wb").close()
        try:
            exports.engine.load(os.path.join(d, "none.RAW"), None, cache_dir=d)
        except Exception:                       # noqa: BLE001 - there is no photo
            pass
        assert os.listdir(d) == ["other.npy"]


def test_measured_depth_unless_the_guess_is_ticked():
    ed = _editor()
    assert not ed.chk_ai_depth.isChecked() and not ed.lf.ai_depth
    ed.compute_depth()
    assert ed.lf.depth is not None and ed.canvas.overlay is not None
    with tempfile.TemporaryDirectory() as d:
        files = exports.save_depth(*ed.lf.depth, os.path.join(d, "a"))
        assert all(os.path.exists(f) for f in files)
        with Image.open(files[2]) as im:
            assert np.asarray(im).shape == ed.lf.depth[0].shape
    grey = exports.depth_picture(np.linspace(0, 1, 100).reshape(10, 10), np.zeros((10, 10)))
    assert np.allclose(grey, 0.35)
    ed.chk_ai_depth.setEnabled(True)
    ed.chk_ai_depth.setChecked(True)            # exports follow, the old map is void
    assert ed.lf.ai_depth and ed.lf.depth is None and ed.canvas.overlay is None


def test_suggests_the_guess_only_for_poor_depth_and_one_photo():
    ed = _editor()
    asked = []

    def depth_map(progress=None, force=False):
        asked.append(ed.lf.ai_depth)
        ed.lf.depth = np.linspace(0, 1, 100).reshape(10, 10), np.ones((10, 10))
        return ed.lf.depth
    ed.lf.depth_map = depth_map
    ed.lf.depth_poor = False
    ed.compute_depth()
    assert ed.depth_hint.isHidden()
    ed.lf.depth_poor = True
    ed.compute_depth()
    assert not ed.depth_hint.isHidden() and asked == [False, False]      # never by itself
    was = editor.upscale.available
    try:
        editor.upscale.available = lambda: False
        offers = []
        ed._offer_ai = offers.append
        ed.guess_depth()
        assert offers and not ed.chk_ai_depth.isChecked()
        editor.upscale.available = lambda: True
        ed.guess_depth()
        assert asked[-1] is True and ed.depth_hint.isHidden() and ed.chk_ai_depth.isChecked()
    finally:
        editor.upscale.available = was
    lf = _synthetic_lf()
    ed.item.edits = dict
    ed._loaded(lf)                              # the next photo is measured again
    assert not ed.chk_ai_depth.isChecked() and not lf.ai_depth


def test_each_photo_keeps_its_depth_choice():
    was, mono = editor.upscale.available, editor.engine._auto_mono
    try:
        editor.engine._auto_mono = lambda: None
        editor.upscale.available = lambda: True
        ed = _editor()
        ed.refresh_ai()
        saved = {}
        ed.item.save_edits = lambda d: (saved.clear(), saved.update(d))
        ed.item.edits = lambda: dict(saved)
        ed._save()
        assert "ai_depth" not in saved
        ed.chk_ai_depth.setChecked(True)
        assert ed._save_timer.isActive()        # kept without touching anything else
        ed._save()
        assert saved["ai_depth"] is True
        lf = _synthetic_lf()
        ed._loaded(lf)                          # opened again: the map is made for clicks
        assert ed.chk_ai_depth.isChecked() and lf.ai_depth and lf.depth is not None
        assert ed.canvas.overlay is None        # without showing it
        assert ed.lbl_guide.isHidden()          # no AI here after all
        lf.depth_source = "AI guess"
        ed._show_guide()
        assert not ed.lbl_guide.isHidden() and "don't use it" in ed.lbl_guide.text()
        lf.guide = lf.depth
        ed._show_guide()
        assert "uses this map" in ed.lbl_guide.text()
        editor.upscale.available = lambda: False
        ed.refresh_ai()                         # the AI is gone: measured, but not forgotten
        ed._save()
        assert not ed.chk_ai_depth.isChecked() and saved["ai_depth"] is True
        editor.upscale.available = lambda: True
        ed.refresh_ai()
        assert ed.chk_ai_depth.isChecked()
        ed.chk_ai_depth.setChecked(False)
        ed._save()
        assert "ai_depth" not in saved
        lf = _synthetic_lf()
        ed._loaded(lf)
        assert lf.depth is None                 # measured: only when asked for
    finally:
        editor.upscale.available, editor.engine._auto_mono = was, mono


def test_exports_with_refocus_use_the_3x_detail():
    ed = _with_live(_editor())
    lf = ed.lf
    steps = []
    left, right = exports.stereo_pair(lf, ed.edits, 0.5, progress=steps.append)
    assert lf.live is not None and left.shape == right.shape == (lf.H * HQ, lf.W * HQ, 3)
    assert exports.wiggle_frames(lf, ed.edits, 0.5, n=2)[0].shape == left.shape
    frames = exports.focus_sweep_frames(lf, ed.edits, n=4)
    assert frames[0].shape == left.shape
    with tempfile.TemporaryDirectory() as d:
        gif = exports.save_animation([np.zeros((990, 800, 3), np.float32)] * 2, os.path.join(d, "a.gif"))
        with Image.open(gif) as im:
            assert max(im.size) == exports.GIF_SIDE
        page = open(exports.living_picture(lf, ed.edits, os.path.join(d, "a.html"), n=3)).read()
        assert f"width:{lf.W * HQ}px" in page and page.count("<img src") == 3


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
