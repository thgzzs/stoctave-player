"""Draw the Stoctave mark for the interface and packaging assets."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPixmap, QBrush


LAVENDER = "#dacaff"
VIOLET = "#392965"


def paint_mark(painter, bounds, brush):
    ink = QBrush(brush).color()
    surface = QColor(VIOLET if ink.lightnessF() >= .5 else LAVENDER)
    fade = QLinearGradient(3, 3, 97, 97)
    fade.setColorAt(0, surface)
    fade.setColorAt(1, QColor(*(round(c * .92) for c in surface.getRgb()[:3])))

    painter.save()
    painter.translate(bounds.left(), bounds.top())
    painter.scale(bounds.width() / 100, bounds.height() / 100)
    frame = QPainterPath(QPointF(34, 3))
    for x, y, cx, cy, end_x, end_y in (
        (66, 3, 72, 3, 77, 8), (92, 23, 97, 28, 97, 34),
        (97, 66, 97, 72, 92, 77), (77, 92, 72, 97, 66, 97),
        (34, 97, 28, 97, 23, 92), (8, 77, 3, 72, 3, 66),
        (3, 34, 3, 28, 8, 23), (23, 8, 28, 3, 34, 3),
    ):
        frame.lineTo(x, y)
        frame.quadTo(cx, cy, end_x, end_y)
    frame.closeSubpath()
    painter.fillPath(frame, QBrush(fade))
    paint_ribbon(painter, QRectF(9, 9, 82, 82), brush)
    painter.restore()


def paint_ribbon(painter, bounds, brush):
    painter.save()
    painter.translate(bounds.left(), bounds.top())
    painter.scale(bounds.width() / 100, bounds.height() / 100)
    path = QPainterPath(QPointF(78, 15))
    path.cubicTo(64, 13, 34, 24, 23, 35)
    path.cubicTo(12, 47, 20, 59, 35, 59)
    path.cubicTo(40, 59, 45, 55, 49, 51)
    path.cubicTo(37, 52, 28, 48, 33, 43)
    path.cubicTo(41, 37, 65, 29, 78, 29)
    path.cubicTo(91, 29, 90, 17, 78, 15)
    path.closeSubpath()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(brush)
    painter.drawPath(path)
    painter.translate(100, 100)
    painter.rotate(180)
    painter.drawPath(path)
    painter.restore()

    center = QPainterPath()
    center.moveTo(.50, .33)
    center.quadTo(.52, .48, .61, .50)
    center.quadTo(.52, .52, .50, .67)
    center.quadTo(.48, .52, .39, .50)
    center.quadTo(.48, .48, .50, .33)
    center.closeSubpath()
    painter.save()
    painter.translate(bounds.left(), bounds.top())
    painter.scale(bounds.width(), bounds.height())
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(brush)
    painter.drawPath(center)
    painter.restore()


def brand_pixmap(edge, ratio, color):
    size = round(edge * ratio)
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_mark(painter, QRectF(0, 0, size, size), QBrush(QColor(color)))
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


def paint_app_icon(painter, edge, *, accent=LAVENDER):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_mark(painter, QRectF(0, 0, edge, edge), QColor(accent))


def app_icon(colors):
    result = QIcon()
    for edge in (16, 24, 32, 48, 64):
        pixmap = QPixmap(edge, edge)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        paint_app_icon(painter, edge, accent=colors["accent"])
        painter.end()
        result.addPixmap(pixmap)
    return result
