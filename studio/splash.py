"""The splash screen, drawn by the processor with the Qt parts the app already has.

It runs as its own small process (`--splash`), so loading the app can't hold it up. The app
(studio/launch.py) writes one line per step to its input, `name|from|to|usual seconds`, and
closes the input when its window is ready. The splash writes `shown` once it is on screen.
At the end it closes its ring, writes `leaving` and fades, while the app's window fades in.

The background is drawn once: a map of which cell each pixel belongs to, and the gaps
between cells. A frame then only changes the cells' colours, and draws the ring and words.
"""
import ctypes
import json
import math
import os
import sys
import threading
import time

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (QBackingStore, QColor, QFont, QGuiApplication, QImage, QPainter,
                           QPainterPath, QPen, QPolygonF, QRegion, QSurfaceFormat, QWindow)

W, H, LX, LY = 480, 300, 117, 150
PITCH, ROW, APOTHEM, RING, TAU = 31.2, 27.02, 13.39, 59.0, math.tau
NIGHT, TILE, FOG, AMBER, UNLIT, TRACK = ((17, 19, 23), (28, 31, 37), (237, 238, 240),
                                         (233, 162, 59), (43, 48, 57), (52, 57, 66))
WORDMARK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "splash",
                        "wordmark.json")


def clamp(x):
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def ease(a, b, x):
    x = clamp((x - a) / (b - a))
    return x * x * x * (x * (x * 6 - 15) + 10)


def sine(x):
    return .5 - .5 * math.cos(math.pi * clamp(x))


def quint(x):
    return 1 - (1 - clamp(x)) ** 5


def crest(x, w):
    x /= w
    return math.exp(-x * x) if -4 < x < 4 else 0.0


def mix(a, b, k):
    return (a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k)


def rgb(c):
    return QColor(int(c[0] + .5), int(c[1] + .5), int(c[2] + .5))


def hexagon(x, y, apothem):
    r = apothem / .8660254
    return QPolygonF([QPointF(x + r * math.cos(TAU * (i + .5) / 6),
                              y + r * math.sin(TAU * (i + .5) / 6)) for i in range(6)])


class Picture:
    def __init__(self, dpr):
        self.dpr = dpr
        self.still = False                      # no ripples: only the ring and words change
        self.cells = []                         # x, y, distance, how clear of the logo and words
        for j in range(-7, 8):
            for i in range(-6, 14):
                x, y = PITCH * (i + (j % 2) / 2), ROW * j
                d, px, py = math.hypot(x, y), x + LX, y + LY
                if d > PITCH * 1.2 and -18 < px < W + 18 and -18 < py < H + 18:
                    away = math.hypot(max(198 - px, 0, px - 424), max(126 - py, 0, py - 190))
                    self.cells.append((px, py, d, min(ease(68, 94, d), ease(4, 32, away))))
        assert len(self.cells) < 256            # one byte per pixel says which cell it's in
        which = self.blank(QImage.Format_Grayscale8)
        p = self.painter(which, smooth=False)
        for n, (x, y, *_) in enumerate(self.cells, 1):
            p.setBrush(QColor(n, n, n))
            p.drawPolygon(hexagon(x, y, PITCH / 2))
        p.end()
        self.data = bytes(which.constBits())
        self.map = QImage(self.data, which.width(), which.height(), which.bytesPerLine(),
                          QImage.Format_Indexed8)
        self.map.setDevicePixelRatio(dpr)
        self.gaps = self.blank()
        self.gaps.fill(rgb(NIGHT))
        p = self.painter(self.gaps)
        p.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        p.setBrush(Qt.black)
        for x, y, *_ in self.cells:
            p.drawPolygon(hexagon(x, y, APOTHEM))
        p.end()
        self.card = self.blank()
        p = self.painter(self.card)
        p.setBrush(Qt.black)
        p.drawRoundedRect(QRectF(0, 0, W, H), 14, 14)
        p.end()
        with open(WORDMARK, encoding="utf-8") as f:
            path = QPainterPath()
            path.setFillRule(Qt.WindingFill)
            for part in json.load(f)["path"]:
                if part[0] == "M":
                    path.moveTo(*part[1:])
                elif part[0] == "L":
                    path.lineTo(*part[1:])
                else:
                    path.cubicTo(*part)
        self.name = self.blank(h=50)
        p = self.painter(self.name)
        p.translate(0, 37)
        p.scale(.4, .4)
        p.setBrush(rgb(FOG))
        p.drawPath(path)
        p.end()

    def blank(self, fmt=QImage.Format_ARGB32_Premultiplied, h=H):
        img = QImage(round(W * self.dpr), round(h * self.dpr), fmt)
        img.setDevicePixelRatio(self.dpr)
        img.fill(0)
        return img

    def painter(self, img, smooth=True):
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, smooth)
        p.setPen(Qt.NoPen)
        return p

    def words(self, text):
        img = self.blank(h=24)
        p = self.painter(img)
        f = QFont("Segoe UI")
        f.setPixelSize(13)
        p.setFont(f)
        p.setPen(QColor("#8A9099"))
        p.drawText(QPointF(0, 14), text)
        p.end()
        return img

    def draw(self, p, t, prog, old, new, turn, shown, scale):
        """One frame. old and new are the step names, turn how far between them."""
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(0, 0, W, H, Qt.transparent)
        if scale != 1:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.translate(W / 2, H / 2)
            p.scale(scale, scale)
            p.translate(-W / 2, -H / 2)
        front = 640 * (1 - math.exp(-1.15 * t))
        start, settle = ease(0, .35, t), ease(.45, 1.25, t)
        dim = 1 - .25 * ease(.5, 1.8, t)
        ripples = []
        for j in (0, 1):
            n = math.floor((t - 1.9) / 2.8) - j
            u = (t - 1.9 - n * 2.8) / 4.6
            if n >= 0 and u < 1 and not self.still:
                ripples.append((30 + 440 * (1 - (1 - u) ** 2),
                                .17 * ease(0, .3, u) * (1 - ease(.45, 1, u))))
        night = rgb(NIGHT).rgb()
        colours, growing = [night], []
        for x, y, d, clear in self.cells:
            ahead = front - d
            if ahead < -10:
                colours.append(night)
                continue
            here = grown = ease(-10, 110, ahead) if ahead < 110 else 1.0
            wave = 0.0
            if ahead < 220:
                wave = .62 * crest(ahead - 50, 42) * start * (1 - .55 * d / 400)
            for where, strength in ripples:
                wave += strength * crest(d - where, 44)
            here *= (1 + (clear - 1) * settle) * dim
            r, g, b = mix(NIGHT, mix(TILE, FOG, wave), here)
            c = 0xFF000000 | int(r + .5) << 16 | int(g + .5) << 8 | int(b + .5)
            if grown < .999:
                colours.append(night)
                growing.append((x, y, .55 + .45 * grown, c))
            else:
                colours.append(c)
        self.map.setColorTable(colours)
        p.drawImage(QPointF(0, 0), self.map)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.setRenderHint(QPainter.Antialiasing)
        p.drawImage(QPointF(0, 0), self.gaps)
        p.setPen(Qt.NoPen)
        for x, y, size, c in growing:
            p.setBrush(QColor.fromRgb(c))
            p.drawPolygon(hexagon(x, y, APOTHEM * size))

        for i in range(7):                      # the mark, lit in turn by progress
            a = TAU * (i - 1) / 6
            x, y = (LX + PITCH * math.cos(a), LY + PITCH * math.sin(a)) if i else (LX, LY)
            k = ease(0, 1.5, prog * 8 - i)
            breath = 0 if self.still else .16 * (.5 - .5 * math.cos(t * 2.4)) * 4 * k * (1 - k)
            come = ease(-.1 + .03 * i, .38 + .03 * i, t)
            lit = mix(UNLIT, AMBER if i < 3 else FOG, clamp(k + breath))
            p.setBrush(rgb(mix(NIGHT, lit, come)))
            p.drawPolygon(hexagon(x, y, APOTHEM * (.7 + .3 * come) * (.95 + .05 * k)))
        come = ease(.25, 1.05, t)
        if come > 0:
            r = 50 + (RING - 50) * (1 - (1 - clamp((t - .25) / 1.1)) ** 4)
            box = QRectF(LX - r, LY - r, 2 * r, 2 * r)
            p.setBrush(Qt.NoBrush)
            p.setOpacity(come)
            p.setPen(QPen(rgb(TRACK), 6))
            p.drawEllipse(box)
            p.setOpacity(come * ease(0, .02, prog))
            p.setPen(QPen(rgb(FOG), 6, Qt.SolidLine, Qt.RoundCap))
            if prog > .9999:
                p.drawEllipse(box)
            else:                               # as a path: drawArc only has 1/16 degree steps
                arc = QPainterPath()
                arc.arcMoveTo(box, 90)
                arc.arcTo(box, 90, -360 * max(prog, .0005))
                p.drawPath(arc)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.setOpacity(sine((t - .62) / .8))
        p.drawImage(QPointF(200, 122 + 12 * (1 - quint((t - .62) / 1.2))), self.name)
        seen, y = sine((t - .78) / .8), 170 + 10 * (1 - quint((t - .78) / 1.2))
        for img, k in ((old, 1 - turn), (new, turn)):
            if img is not None and k > 0:
                p.setOpacity(seen * sine(k))
                p.drawImage(QPointF(202, y), img)
        p.setOpacity(shown)
        p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        p.drawImage(QPointF(0, 0), self.card)


def next_frame(hz):
    """Returns a function that waits for the screen's next refresh."""
    if sys.platform == "win32":
        flush = ctypes.windll.dwmapi.DwmFlush
        return lambda: flush() and time.sleep(1 / hz)   # it fails at once if it can't wait
    last = [time.perf_counter()]

    def wait():
        last[0] = max(last[0] + 1 / hz, time.perf_counter())
        time.sleep(max(0, last[0] - time.perf_counter()))
    return wait


def motion_wanted():
    """Whether Windows' own "Animation effects" setting is on."""
    if sys.platform != "win32":
        return True
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
    return bool(on.value)


def announce(win):
    """Tell the app to fade in now, and stay above its window while fading."""
    if sys.platform == "win32" and QGuiApplication.platformName() == "windows":
        topmost, keep = ctypes.c_void_p(-1), 0x0001 | 0x0002 | 0x0010   # size, place, focus
        ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(int(win.winId())), topmost,
                                          0, 0, 0, 0, keep)
    tell(b"leaving\n")


def tell(line):
    try:
        os.write(1, line)
    except OSError:
        pass


def main(log=None):
    app = QGuiApplication(sys.argv[:1])
    steps, loaded = [], threading.Event()

    def listen():
        try:
            with open(0, "rb", closefd=False) as f:     # a packaged app may have no sys.stdin
                for line in f:
                    name, a, b, seconds = line.decode().strip().split("|")
                    steps.append((name, float(a), float(b), float(seconds)))
        except (OSError, ValueError):
            pass
        loaded.set()                            # also when the app has gone away
    threading.Thread(target=listen, daemon=True).start()

    win = QWindow()
    win.setSurfaceType(QWindow.RasterSurface)
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    win.setFormat(fmt)
    win.setFlags(Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
    screen = app.primaryScreen()
    win.setGeometry(QRect(screen.availableGeometry().center() - QPoint(W // 2, H // 2),
                          screen.availableGeometry().center() + QPoint(W // 2 - 1, H // 2 - 1)))
    store = QBackingStore(win)
    store.resize(win.size())
    pic = Picture(screen.devicePixelRatio())
    region, period = QRegion(0, 0, W, H), 1 / max(30, screen.refreshRate())
    wait = next_frame(1 / period)
    pic.still, slow = not motion_wanted(), 0
    win.show()
    app.processEvents()

    t = prog = speed = began = 0.0
    step, old, new, turn, end = None, None, None, 1.0, None
    told = shown = False
    last = time.perf_counter()
    while True:
        now = time.perf_counter()
        dt, last = now - last, now
        if dt < 3 * period:                     # even steps: the clock's own jitter would show
            dt = period + .1 * (dt - period)
        dt = min(dt, .25 if pic.still else .05)
        t += dt
        if steps and turn >= 1:                 # one step's name fades into the next
            step, began = steps.pop(0), t
            old, new, turn = new, pic.words(step[0]), 0.0
        turn = min(1.0, turn + dt / .42)
        done = loaded.is_set() and not steps
        goal = 1.0 if done else 0.0
        if step and not done:
            goal = step[1] + (step[2] - step[1]) * (1 - math.exp(-(t - began) / step[3]))
        w = 20 if done else 3.2
        for _ in range(4):
            speed += dt / 4 * (w * w * (goal - prog) - 2 * w * speed)
            prog = min(1.0, prog + dt / 4 * speed)
        if end is None and done and prog > .98 and t > 1.8:
            end = t                             # the ring closes in the moment before the fade
        if end is not None and not told and t > end + .1:
            told = True
            announce(win)
        leave = sine((t - end - .1) / .4) if end is not None else 0.0
        if leave >= 1:
            break
        store.beginPaint(region)
        p = QPainter(store.paintDevice())
        if pic.still:
            pic.draw(p, 60, prog, None, new, 1, 1, 1)
        else:
            pic.draw(p, t, prog, old, new, turn, math.sin(clamp(t / .32) * math.pi / 2) - leave,
                     1 - .03 * leave)
        p.end()
        store.endPaint()
        store.flush(region)
        if not shown:
            shown = True
            tell(b"shown\n")
        if log is not None:
            log.append((now, time.perf_counter() - now))
        app.processEvents()
        # a PC that can't draw 20 frames a second gets the still version instead
        slow = slow + 1 if time.perf_counter() - now > .05 else 0
        pic.still = pic.still or slow >= 8
        if pic.still:
            time.sleep(.1)
        wait()
    win.hide()
    return 0


if __name__ == "__main__":
    sys.exit(main())
