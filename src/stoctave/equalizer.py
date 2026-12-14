"""Floating ten-band equalizer anchored to the playback dock."""
from __future__ import annotations

from time import monotonic

from PySide6.QtCore import QPoint, QPointF, QRectF, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QSlider, QStyle, QWidget

from .ui import RADIUS_TRANSPORT, ChoiceBox, GlassPanel, blend, label, stack


FREQUENCIES = ((29, "29"), (59, "59"), (119, "119"), (237, "237"), (474, "474"), (947, "947"),
               (1890, "1.9k"), (3770, "3.8k"), (7530, "7.5k"), (15000, "15k"))
PRESETS = {"Flat": (0,) * 10, "Warm": (3, 3, 2, 1, 0, 0, -1, -1, -2, -2),
           "Vocal presence": (-2, -2, -1, 0, 1, 2, 3, 2, 0, -1)}


class EqualizerBand(QSlider):
    def __init__(self, colors, width):
        super().__init__(Qt.Orientation.Vertical)
        self.colors = colors
        self.setFixedWidth(width)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setRange(-12, 12)
        self.setPageStep(3)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def limits(self):
        inset = max(6, self.width() * .25)
        return inset, max(inset + 1, self.height() - inset)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        x = self.width() / 2
        top, bottom = self.limits()
        center = (top + bottom) / 2
        y = bottom - (bottom - top) * (self.sliderPosition() - self.minimum()) / (self.maximum() - self.minimum())
        accent = self.colors["accent"] if self.isEnabled() else self.colors["line"]
        p.setPen(QPen(QColor(self.colors["line"]), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(x, top), QPointF(x, bottom))
        p.setPen(QPen(QColor(accent), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if y != center:
            p.drawLine(QPointF(x, center), QPointF(x, y))
        p.setPen(QPen(QColor(self.colors["dim"]), 1))
        p.drawLine(QPointF(x - 5, center), QPointF(x + 5, center))
        handle = QRectF(x - self.width() * .34, y - 4, self.width() * .68, 8)
        fill = QLinearGradient(handle.topLeft(), handle.bottomLeft())
        fill.setColorAt(0, blend(accent, self.colors["rim"], .4))
        fill.setColorAt(1, QColor(accent))
        p.setPen(QPen(QColor(self.colors["text"] if self.hasFocus() else self.colors["line"]), 1))
        p.setBrush(fill)
        p.drawRoundedRect(handle, 4, 4)

    def move_to(self, y):
        top, bottom = self.limits()
        self.setSliderPosition(QStyle.sliderValueFromPosition(self.minimum(), self.maximum(),
                                                             round(y - top), round(bottom - top), True))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setSliderDown(True)
            self.move_to(event.position().y())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.move_to(event.position().y())
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.isSliderDown() and event.button() == Qt.MouseButton.LeftButton:
            self.move_to(event.position().y())
            self.setSliderDown(False)
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class EqualizerPopup(QWidget):
    def __init__(self, host):
        super().__init__(host, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.host = host
        self.setAccessibleName(host.text("Equalizer"))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        root = stack(self, margins=2)
        panel = GlassPanel(host.colors(), radius=RADIUS_TRANSPORT, vertical=True, floating=True, bright=True, opacity=246)
        root.addWidget(panel)
        content = stack(panel, margins=(16, 12, 16, 14), spacing=11)

        header = QWidget()
        row = stack(header, horizontal=True, spacing=7)
        row.addWidget(label(host.text("Equalizer"), "section"), 1)
        self.preset = ChoiceBox()
        self.preset.setAccessibleName(host.text("Preset"))
        for name in ("Custom", *PRESETS):
            self.preset.addItem(host.text(name), name)
        row.addWidget(self.preset)
        row.addWidget(host.control("Close equalizer", "close", self.close, size=28))
        content.addWidget(header)

        self.bands = []
        self.values = []
        bank = QWidget()
        row = stack(bank, horizontal=True, spacing=1)
        available = host.engine.supports("equalizer-10bands")
        for frequency, short in FREQUENCIES:
            column = QWidget()
            controls = stack(column, spacing=4)
            value = label("", "mono")
            value.setAlignment(Qt.AlignmentFlag.AlignCenter)
            controls.addWidget(value)
            slider = EqualizerBand(host.colors(), min(25, host.ui_size(20)))
            slider.setAccessibleName(f"{frequency} Hz")
            slider.setEnabled(available)
            slider.valueChanged.connect(self.apply_sliders)
            controls.addWidget(slider, 1, Qt.AlignmentFlag.AlignHCenter)
            caption = label(short, "mono")
            caption.setToolTip(f"{frequency} Hz")
            caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
            controls.addWidget(caption)
            self.values.append(value)
            self.bands.append(slider)
            row.addWidget(column, 1)
        content.addWidget(bank, 1)
        self.clip_until = 0
        self.peak = label(host.text("Post-DSP peak") + "  —", "muted")
        content.addWidget(self.peak)
        self.peak.setVisible(host.engine.meter is not None)
        self.headroom = label("", "muted")
        self.headroom.setWordWrap(True)
        content.addWidget(self.headroom)
        self.preset.setEnabled(available)
        self.preset.currentIndexChanged.connect(self.apply_preset)
        if not available:
            message = label(host.text("The GStreamer equalizer plug-in is unavailable."), "muted")
            message.setWordWrap(True)
            content.addWidget(message)
        self.sync()

    def show_peak(self, db):
        now = monotonic()
        if db >= -.001:
            self.clip_until = now + 2
        if now < self.clip_until:
            self.peak.setText(self.host.text("Possible clipping after DSP"))
        else:
            self.peak.setText(self.host.text("Post-DSP peak") + f"  {max(-120, db):.1f} dBFS")

    def sync(self):
        bands = tuple(self.host.dsp["bands"])
        peak = max(bands, default=0)
        self.headroom.setVisible(not self.host.dsp.get("auto_headroom") and peak > 0 and self.host.dsp.get("preamp", 0) > -peak)
        self.headroom.setText(self.host.text("Boosts may clip. Try a preamp of {gain} dB or lower in Audio.").format(
            gain=-min(20, peak + 3)))
        preset = next((name for name, levels in PRESETS.items() if levels == bands), "Custom")
        with QSignalBlocker(self.preset):
            self.preset.setCurrentIndex(self.preset.findData(preset))
        for slider, value, level in zip(self.bands, self.values, bands):
            if slider.value() != level:
                with QSignalBlocker(slider):
                    slider.setValue(level)
            reading = f"{level:+d}" if level else "0"
            if reading != value.text():
                value.setText(reading)
                slider.setToolTip(f"{slider.accessibleName()} · {reading} dB")

    def apply_sliders(self):
        self.host.apply_equalizer([slider.value() for slider in self.bands])
        self.sync()

    def apply_preset(self):
        if bands := PRESETS.get(self.preset.currentData()):
            self.host.apply_equalizer(list(bands))
            self.sync()

    def position_above_dock(self):
        anchor = self.host.equalizer_button
        dock = self.host.transport_panel
        screen = self.host.screen().availableGeometry()
        dock_top = dock.mapToGlobal(QPoint()).y()
        available_height = max(160, dock_top - screen.top() - 9)
        self.resize(min(screen.width() - 12, self.host.width() - 18, self.host.ui_size(570)),
                    min(available_height, max(202, self.host.ui_size(224))))
        center = anchor.mapToGlobal(anchor.rect().center())
        host_left = self.host.mapToGlobal(QPoint()).x()
        left = max(screen.left() + 4, host_left + 7)
        right = min(screen.right() - 4, host_left + self.host.width() - 7)
        x = min(max(left, center.x() - self.width() // 2), max(left, right - self.width()))
        y = max(screen.top() + 4, dock_top - self.height() - 5)
        self.move(x, y)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)
