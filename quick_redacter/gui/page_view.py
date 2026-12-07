"""The page canvas: shows a rendered page, overlays redaction boxes, lets the
user draw new boxes and click boxes to include/exclude them."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene,
                               QGraphicsView)


@dataclass
class Overlay:
    rect: QRectF  # scene coordinates
    key: str | None
    style: str  # "on" | "off" | "find"
    tooltip: str = ""


_STYLES = {
    "on": (QColor(0, 0, 0, 120), QPen(QColor(220, 40, 40), 1.2)),
    "off": (QColor(0, 0, 0, 0), QPen(QColor(120, 120, 120), 1.2, Qt.DashLine)),
    "find": (QColor(255, 210, 0, 90), QPen(QColor(230, 170, 0), 1.0)),
    "focus": (QColor(0, 0, 0, 0), QPen(QColor(30, 120, 255), 2.5)),
}


class PageView(QGraphicsView):
    areaDrawn = Signal(QRectF)  # scene coordinates
    overlayClicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setBackgroundBrush(QColor(90, 90, 96))
        self.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self._pix_item: QGraphicsPixmapItem | None = None
        self._draw_mode = False
        self._origin: QPointF | None = None
        self._band: QGraphicsRectItem | None = None

    # ---------------------------------------------------------------- content
    def show_page(self, pixmap: QPixmap, overlays: list[Overlay], focus: QRectF | None = None,
                  keep_scroll: bool = True):
        h = self.horizontalScrollBar().value()
        v = self.verticalScrollBar().value()
        sc = self.scene()
        sc.clear()
        self._band = None
        self._pix_item = sc.addPixmap(pixmap)
        size = pixmap.deviceIndependentSize()
        sc.setSceneRect(QRectF(-20, -20, size.width() + 40, size.height() + 40))
        for ov in overlays:
            brush, pen = _STYLES[ov.style]
            item = sc.addRect(ov.rect, pen, QBrush(brush))
            item.setData(0, ov.key)
            if ov.tooltip:
                item.setToolTip(ov.tooltip)
        if focus is not None:
            brush, pen = _STYLES["focus"]
            sc.addRect(focus.adjusted(-3, -3, 3, 3), pen, QBrush(brush))
            self.centerOn(focus.center())
        elif keep_scroll:
            self.horizontalScrollBar().setValue(h)
            self.verticalScrollBar().setValue(v)

    def clear(self):
        self.scene().clear()
        self._pix_item = None

    # ---------------------------------------------------------------- drawing
    def set_draw_mode(self, on: bool):
        self._draw_mode = on
        self.viewport().setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)

    def mousePressEvent(self, ev):
        if ev.button() != Qt.LeftButton or self._pix_item is None:
            return super().mousePressEvent(ev)
        pos = self.mapToScene(ev.position().toPoint())
        if self._draw_mode:
            self._origin = pos
            self._band = self.scene().addRect(QRectF(pos, pos), QPen(QColor(30, 120, 255), 1.5, Qt.DashLine),
                                              QBrush(QColor(30, 120, 255, 40)))
            return
        for item in self.scene().items(pos):
            key = item.data(0)
            if key:
                self.overlayClicked.emit(key)
                return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._draw_mode and self._origin is not None and self._band is not None:
            pos = self.mapToScene(ev.position().toPoint())
            self._band.setRect(QRectF(self._origin, pos).normalized())
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._draw_mode and self._origin is not None and self._band is not None:
            rect = self._band.rect()
            self.scene().removeItem(self._band)
            self._band = None
            self._origin = None
            if rect.width() > 3 and rect.height() > 3:
                self.areaDrawn.emit(rect)
            return
        super().mouseReleaseEvent(ev)
