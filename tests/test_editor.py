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
    ed.cmb_size.setCurrentIndex(next(i for i, (_, m, up, x) in enumerate(editor.UPSCALE_CHOICES)
                                     if (m, up, x) == ("sensor", scale, None)))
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
    assert editor.UPSCALE_CHOICES[ed.cmb_size.currentIndex()][1:] == ("sensor", HQ, None)
    big = next(c for c in editor.UPSCALE_CHOICES if "big prints" in c[0])
    assert big[1:3] == ("sensor", HQ) and big[3]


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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
