"""Image canvas: fit-to-window display with zoom/pan, click reporting and an
optional overlay (depth map, focus marker)."""
from __future__ import annotations
import numpy as np
from PySide6.QtCore import Qt, Signal, QPointF, QRectF
from PySide6.QtGui import QImage, QPainter, QPixmap, QColor, QPen
from PySide6.QtWidgets import QWidget


def to_qimage(img):
    a = np.ascontiguousarray((np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)) \
        if img.dtype != np.uint8 else np.ascontiguousarray(img)
    if a.ndim == 2:
        a = np.ascontiguousarray(np.repeat(a[..., None], 3, -1))
    h, w = a.shape[:2]
    return QImage(a.data, w, h, 3 * w, QImage.Format_RGB888).copy()


class ImageView(QWidget):
    clicked = Signal(float, float)      # normalized (0..1) image coords
    hovered = Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pix = None
        self.overlay = None
        self.overlay_alpha = 0.0
        self.marker = None
        self.zoom = 0.0                  # 0 = fit
        self.pan = QPointF(0, 0)
        self._drag = None
        self.setMouseTracking(True)
        self.setMinimumSize(320, 320)
        self.setCursor(Qt.CrossCursor)
        self.message = "Open a photo from the Library"

    def set_image(self, img):
        self.pix = QPixmap.fromImage(to_qimage(img)) if img is not None else None
        self.update()

    def set_overlay(self, img, alpha=0.6):
        self.overlay = QPixmap.fromImage(to_qimage(img)) if img is not None else None
        self.overlay_alpha = alpha
        self.update()

    def _target(self):
        if not self.pix:
            return QRectF()
        W, H = self.width(), self.height()
        pw, ph = self.pix.width(), self.pix.height()
        s = min(W / pw, H / ph) if self.zoom == 0 else self.zoom
        w, h = pw * s, ph * s
        return QRectF((W - w) / 2 + self.pan.x(), (H - h) / 2 + self.pan.y(), w, h)

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(24, 24, 26))
        if not self.pix:
            p.setPen(QColor(150, 150, 150))
            p.drawText(self.rect(), Qt.AlignCenter, self.message)
            return
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        r = self._target()
        p.drawPixmap(r, self.pix, QRectF(self.pix.rect()))
        if self.overlay and self.overlay_alpha > 0:
            p.setOpacity(self.overlay_alpha)
            p.drawPixmap(r, self.overlay, QRectF(self.overlay.rect()))
            p.setOpacity(1)
        if self.marker:
            x = r.left() + self.marker[0] * r.width()
            y = r.top() + self.marker[1] * r.height()
            p.setPen(QPen(QColor(255, 210, 60), 2))
            p.drawEllipse(QPointF(x, y), 14, 14)
            p.drawLine(QPointF(x - 22, y), QPointF(x - 8, y))
            p.drawLine(QPointF(x + 8, y), QPointF(x + 22, y))

    def _norm(self, pos):
        r = self._target()
        if r.width() <= 0:
            return None
        x = (pos.x() - r.left()) / r.width()
        y = (pos.y() - r.top()) / r.height()
        return (x, y) if 0 <= x <= 1 and 0 <= y <= 1 else None

    def mousePressEvent(self, e):
        if e.button() == Qt.MiddleButton or (e.button() == Qt.LeftButton and e.modifiers() & Qt.ShiftModifier):
            self._drag = (e.position(), QPointF(self.pan))
            return
        if e.button() == Qt.LeftButton:
            n = self._norm(e.position())
            if n:
                self.marker = n
                self.update()
                self.clicked.emit(*n)

    def mouseMoveEvent(self, e):
        if self._drag:
            start, pan0 = self._drag
            self.pan = pan0 + (e.position() - start)
            self.update()
        else:
            n = self._norm(e.position())
            if n:
                self.hovered.emit(*n)

    def mouseReleaseEvent(self, e):
        self._drag = None

    def wheelEvent(self, e):
        if not self.pix:
            return
        cur = self._target().width() / self.pix.width()
        f = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
        self.zoom = max(0.25, min(16.0, cur * f))
        self.update()

    def mouseDoubleClickEvent(self, e):
        self.zoom, self.pan = 0.0, QPointF(0, 0)
        self.update()
