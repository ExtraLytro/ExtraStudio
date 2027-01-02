"""Offline tests for the splash screen and how the app's window takes over from it.

    .venv/Scripts/python tests/test_splash.py
"""
import os
import subprocess
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from studio import app as studio_app, launch, splash  # noqa: E402

APP = QApplication.instance() or QApplication([])


def spin(until, seconds=10):
    end = time.monotonic() + seconds
    while not until() and time.monotonic() < end:
        APP.processEvents()
        time.sleep(.002)
    return until()


def frame(picture, t, prog):
    img = picture.blank()
    p = QPainter(img)
    picture.draw(p, t, prog, None, picture.words("Loading…"), 1, 1, 1)
    p.end()
    return img


def test_picture():
    for dpr in (1.0, 1.5):
        pic = splash.Picture(dpr)
        img = frame(pic, 10, 1)
        assert img.size().width() == round(480 * dpr)

        def at(x, y, img=img, dpr=dpr):
            return img.pixelColor(round(x * dpr), round(y * dpr))
        assert at(117, 150).name() == "#e9a23b"                     # lit cells
        assert at(117 + 31.2, 150).name() == "#e9a23b"
        assert at(117 - 31.2, 150).name() == "#edeef0"
        assert at(0, 0).alpha() == 0                                # round corners
        assert frame(pic, 10, 0).pixelColor(round(117 * dpr), round(150 * dpr)).name() == "#2b3039"
    pic.still = True                                                # nothing moves
    assert frame(pic, 60, .5) == frame(pic, 61, .5)


def test_process_waits_for_the_app():
    s = launch.Splash([sys.executable, "-m", "studio", "--splash"])
    s.step("Loading the editor…", 0, .5, .2)
    assert not s.leaving.wait(3.5), "left before the app was ready"
    s.step("Opening the window…", .5, .9, .2)
    t = time.monotonic()
    s.finish()
    assert s.shown.is_set() and s.leaving.wait(5)
    assert time.monotonic() - t < 2
    assert s.process.wait(5) == 0


def test_splash_cannot_stop_the_app():
    for args in (["no-such-program-here"], [sys.executable, "-c", "raise SystemExit(3)"]):
        s = launch.Splash(args)
        assert s.leaving.wait(10)
        s.step("Loading…", 0, 1, 1)
        w = QWidget()
        studio_app.reveal(w, s)
        assert w.isVisible() and w.windowOpacity() == 1
        s.stop()
    w = QWidget()
    studio_app.reveal(w, None)
    assert w.isVisible()


def test_window_fades_in_when_the_splash_leaves():
    # a splash that says it's leaving a while after the app is ready
    s = launch.Splash([sys.executable, "-c", "import sys, time; print('shown', flush=True); sys.stdin.read(); time.sleep(.5);"
                       "print('leaving', flush=True); time.sleep(.5)"])
    assert s.shown.wait(10)
    w, seen = QWidget(), []
    studio_app.reveal(w, s)
    assert w.isVisible() and w.windowOpacity() == 0     # ready, but not seen yet
    assert spin(lambda: s.leaving.is_set())

    def done():
        seen.append(w.windowOpacity())
        return seen[-1] == 1
    assert spin(done)
    assert seen == sorted(seen) and len(set(seen)) > 5, seen
    s.stop()


def test_window_appears_when_the_splash_hangs():
    s = launch.Splash([sys.executable, "-c", "import time; print('shown', flush=True); time.sleep(30)"])
    assert s.shown.wait(10)
    w = QWidget()
    studio_app.reveal(w, s)
    assert w.windowOpacity() == 0
    assert spin(lambda: w.windowOpacity() == 1, 8)
    s.process.wait(5)                                   # and the splash is gone


def test_wayland_window_waits_hidden():
    s = launch.Splash([sys.executable, "-c", "import sys, time; print('shown', flush=True);"
                       "sys.stdin.read(); time.sleep(.3); print('leaving', flush=True)"])
    assert s.shown.wait(10)
    w, name = QWidget(), studio_app.QApplication.platformName
    studio_app.QApplication.platformName = staticmethod(lambda: "wayland")
    try:
        studio_app.reveal(w, s)
    finally:
        studio_app.QApplication.platformName = name
    assert not w.isVisible()
    assert spin(w.isVisible) and s.leaving.is_set() and w.windowOpacity() == 1


def test_late_splash_is_dropped():
    # the app was ready first: no waiting, and no splash over the open window
    s = launch.Splash([sys.executable, "-c", "import time; time.sleep(30)"])
    w = QWidget()
    studio_app.reveal(w, s)
    assert w.isVisible() and w.windowOpacity() == 1
    s.process.wait(5)


def test_starts_before_anything_heavy():
    code = ("import sys, studio.launch; "
            "sys.exit(any(m.startswith(('PySide6', 'numpy', 'torch')) for m in sys.modules))")
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT).returncode == 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
