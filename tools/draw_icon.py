"""Regenerate the Stoctave lockups, PNG app icon and Windows ICO."""
from pathlib import Path
from struct import pack

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QImage, QPainter, QPen, QRadialGradient

from stoctave.brand import LAVENDER, VIOLET, paint_app_icon, paint_mark

ROOT = Path(__file__).resolve().parents[1]


def image(width, height):
    canvas = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    return canvas


def png(icon):
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not icon.save(buffer, "PNG"):
        raise OSError("Could not encode the Stoctave icon.")
    return bytes(buffer.data())


def app_icons():
    sizes = (16, 24, 32, 48, 64, 128, 256)
    output = pack("<HHH", 0, 1, len(sizes))
    data = bytearray()
    for size in sizes:
        canvas = image(size, size)
        painter = QPainter(canvas)
        paint_app_icon(painter, size)
        painter.end()
        encoded = png(canvas)
        offset = 6 + 16 * len(sizes) + len(data)
        output += pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(encoded), offset)
        data.extend(encoded)
    (ROOT / "src/stoctave/stoctave.png").write_bytes(encoded)
    (ROOT / "packaging/stoctave.ico").write_bytes(output + data)


def lockup(variant, color):
    canvas = image(700, 160)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_mark(painter, QRectF(19, 18, 126, 126), QColor(color))
    font = QFont("Geist")
    font.setPixelSize(112)
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(QRectF(152, 0, 520, 149), Qt.AlignmentFlag.AlignVCenter, "stoctave")
    painter.end()
    (ROOT / "docs/brand" / f"stoctave-{variant}.png").write_bytes(png(canvas))


def cover():
    canvas = image(1200, 800)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    halo = QRadialGradient(QPointF(600, 400), 650)
    halo.setColorAt(0, QColor("#382a59"))
    halo.setColorAt(.58, QColor("#1a192d"))
    halo.setColorAt(1, QColor("#0d0e16"))
    painter.fillRect(canvas.rect(), halo)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for radius in range(230, 700, 60):
        color = QColor("#bba5ff")
        color.setAlpha(max(8, 38 - (radius - 230) // 16))
        painter.setPen(QPen(color, 1))
        painter.drawEllipse(QPointF(600, 400), radius, radius)
    paint_mark(painter, QRectF(410, 210, 380, 380), QColor(LAVENDER))
    painter.end()
    if not canvas.save(str(ROOT / "docs/brand/stoctave-cover.webp"), "WEBP", 90):
        raise OSError("Could not encode the Stoctave cover.")


if __name__ == "__main__":
    app = QGuiApplication([])
    QFontDatabase.addApplicationFont(str(ROOT / "src/stoctave/fonts/Geist.ttf"))
    (ROOT / "docs/brand").mkdir(exist_ok=True)
    app_icons()
    lockup("light", LAVENDER)
    lockup("dark", VIOLET)
    cover()
