"""Shared native widgets, palette and artwork presentation."""
from __future__ import annotations

import hashlib
import json
import re
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QAbstractTableModel, QEvent, QEasingCurve, QMimeData, QModelIndex, QObject, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QDrag, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QIcon, QImage, QImageReader, QKeySequence, QLinearGradient, QPalette, QRadialGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRegion
from PySide6.QtWidgets import QCheckBox, QStyleOptionButton, QTabBar, QStyleOptionTab, QAbstractItemView, QApplication, QComboBox, QFrame, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListView, QListWidget, QMenu, QPushButton, QSizePolicy, QSlider, QSpinBox, QStyle, QStyledItemDelegate, QStyleOptionComboBox, QStyleOptionSpinBox, QStyleOptionViewItem, QStylePainter, QTableView, QToolTip, QVBoxLayout, QWidget

from .library import PAGE, clock

# Geometry in Qt logical pixels, independent of monitor pixel density.
RADIUS_XS, RADIUS_SM, RADIUS_MD, RADIUS_LG = 4, 8, 10, 12
RADIUS_XL, RADIUS_PANEL, RADIUS_TRANSPORT = 16, 18, 20
RADIUS_FULL = None
SPACE = 4
ICON_EDGE = 18
MIN_TARGET = 28
PLAY_EDGE = 50


def full_radius(width, height):
    return max(0, min(width, height) / 2)


def radius_for(rect, role=RADIUS_FULL):
    limit = full_radius(rect.width(), rect.height())
    return limit if role is RADIUS_FULL else min(role, limit)


TRACK_DRAG = "application/x-stoctave-track-ids"
QUEUE_DISPLAY = Qt.ItemDataRole.UserRole + 1
SANS_FAMILIES = ("Geist", "Inter", "Segoe UI", "DejaVu Sans")
MONO_FAMILIES = ("Geist Mono", "Cascadia Mono", "Consolas", "DejaVu Sans Mono")
PAGE_TITLE = (24, 600)
NAVIGATION = (14, 500)
CONTROL = (13, 500)
TRACK_TITLE = (14, 400)
TRACK_META = (13, 400)
TERTIARY = (12, 400)
READOUT = (11, 500)


def scaled_text(pixels, scale):
    return round(pixels * scale / 100)


def role_font(role, scale, families=SANS_FAMILIES):
    font = QFont()
    font.setFamilies(families)
    font.setPixelSize(scaled_text(role[0], scale))
    font.setWeight(QFont.Weight(role[1]))
    return font


class WheelScroll(QObject):
    """Ease classic wheel steps. Leave trackpad gestures and ScrollBar input to Qt."""

    def __init__(self, view, motion_enabled):
        super().__init__(view)
        self.bar = view.verticalScrollBar()
        self.motion_enabled = motion_enabled
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(115)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(lambda value: self.bar.setValue(int(value)))
        self.bar.sliderPressed.connect(self.animation.stop)
        view.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Wheel:
            return False
        delta = event.angleDelta()
        if (not self.motion_enabled() or event.modifiers() != Qt.KeyboardModifier.NoModifier
                or event.phase() != Qt.ScrollPhase.NoScrollPhase or not event.pixelDelta().isNull()
                or delta.x() or not delta.y()):
            self.animation.stop()
            return False
        current = self.bar.value()
        target = self.animation.endValue() if self.animation.state() == QVariantAnimation.State.Running else current
        if (target - current) * delta.y() > 0:
            target = current
        target = max(self.bar.minimum(), min(self.bar.maximum(), target - round(delta.y() * 0.58)))
        if target == current:
            return False
        self.move_to(target)
        return True

    def move_to(self, target, *, duration=115):
        self.animation.stop()
        target = max(self.bar.minimum(), min(self.bar.maximum(), target))
        self.animation.setDuration(duration)
        self.animation.setStartValue(self.bar.value())
        self.animation.setEndValue(target)
        self.animation.start()


THEMES = {
    "Dark": dict(bg="#101112", rail="#151718", panel="#1b1d1e", raised="#242728", hover="#303334",
                 line="#4a4d4e", text="#f3f5f5", dim="#bac2c2", tint="#65d9bc"),
    "Light": dict(bg="#eff1f1", rail="#e7ebeb", panel="#f9fbfb", raised="#e9eded", hover="#dde3e3",
                  line="#aab9b9", text="#172121", dim="#495858", tint="#087a65"),
    "OLED": dict(bg="#000000", rail="#090a0a", panel="#111313", raised="#1d2020", hover="#272b2b",
                 line="#3b4141", text="#f6f8f8", dim="#c3cbcb", tint="#77e2c6"),
}
CLASSIC = {
    "Dark": dict(bg="#0d0e16", rail="#151725", panel="#1b1d2e", raised="#262941", hover="#353953",
                 line="#3f435e", text="#f7f7ff", dim="#bac1d7", accent="#c1adff", on_accent="#191127",
                 tint="#7859ee", canvas="#281e4b", rim="#c7bdff"),
    "Light": dict(bg="#f3f1fc", rail="#eae7f8", panel="#fcfbff", raised="#ebe7f7", hover="#e1daf6",
                  line="#cdc5e3", text="#221936", dim="#514864", accent="#5636ac", on_accent="#ffffff",
                  tint="#734bdb", canvas="#e4dbff", rim="#ffffff"),
    "OLED": dict(bg="#000000", rail="#0a0910", panel="#120f1b", raised="#211b30", hover="#2e2542",
                 line="#3b3250", text="#f6f3ff", dim="#c2b8d0", accent="#cdbaff", on_accent="#1a122a",
                 tint="#8969f3", canvas="#000000", rim="#b0a0d9"),
}


def _luminance(value):
    color = QColor(value)
    linear = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
              for c in (color.redF(), color.greenF(), color.blueF())]
    return sum(c * w for c, w in zip(linear, (.2126, .7152, .0722)))


def contrast(first, second):
    low, high = sorted((_luminance(first), _luminance(second)))
    return (high + .05) / (low + .05)


def theme_palette(theme, accent=""):
    if not QColor(accent).isValid():
        return CLASSIC.get(theme, CLASSIC["Dark"]).copy()
    colors = THEMES.get(theme, THEMES["Dark"]).copy()
    light = theme == "Light"
    colors["tint"] = QColor(accent).name()
    tint = colors["tint"]
    surfaces = {"bg": .025, "rail": .045, "panel": .04, "raised": .055, "hover": .08, "line": .14}
    for name, amount in surfaces.items():
        if name != "bg" or theme != "OLED":
            colors[name] = blend(colors[name], tint, amount).name()
    colors["canvas"] = blend(colors["bg"], tint, .12 if light else .18).name()
    colors["rim"] = blend("#ffffff" if light else colors["line"], tint, .28 if light else .5).name()
    for step in range(21):
        candidate = blend(tint, "#000000" if light else "#ffffff", step / 20).name()
        if min(contrast(candidate, colors[surface]) for surface in ("bg", "panel", "raised", "hover")) >= 4.5:
            colors["accent"] = candidate
            break
    colors["on_accent"] = max(("#000000", "#ffffff"), key=lambda ink: contrast(ink, colors["accent"]))
    return colors


def widget_palette(colors):
    palette = QPalette()
    roles = {"Window": "bg", "WindowText": "text", "Base": "panel", "AlternateBase": "rail", "Text": "text",
             "Button": "raised", "ButtonText": "text", "Highlight": "accent", "HighlightedText": "on_accent",
             "PlaceholderText": "dim", "ToolTipBase": "panel", "ToolTipText": "text", "Link": "accent"}
    for role, name in roles.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(colors[name]))
    return palette


@lru_cache(maxsize=1)
def register_fonts():
    """Load the packaged variable fonts through Qt, without requiring a system install."""
    loaded = set()
    fonts = Path(__file__).with_name("fonts")
    for name in ("Geist.ttf", "GeistMono.ttf"):
        font_id = QFontDatabase.addApplicationFont(str(fonts / name))
        if font_id >= 0:
            loaded.update(QFontDatabase.applicationFontFamilies(font_id))
    if "Geist" in loaded:
        font = QGuiApplication.font()
        font.setFamilies(SANS_FAMILIES)
        QGuiApplication.setFont(font)
    return frozenset(loaded)


def stylesheet(colors, density="Cozy", text_scale=100):
    def font_style(role):
        return f"font-size:{role[0]}px; font-weight:{role[1]};"

    sans = ",".join(map(repr, SANS_FAMILIES))
    mono = ",".join(map(repr, MONO_FAMILIES))
    c = colors
    scale = 9 if density == "Compact" else 11
    soft_line = blend(c["bg"], c["line"], .68).name()
    surface_edge = blend(c["line"], c["text"], .11).name()
    play_shadow = blend(c["accent"], c["bg"], .18).name()
    active_control = blend(c["raised"], c["accent"], .16).name()
    close_hover = '#f8cbd5' if _luminance(c['bg']) > .5 else '#602940'
    sheet = f"""
    QWidget {{ color:{c['text']}; font-family:{sans}; font-size:13px; }}
    QMainWindow {{ background:transparent; }}
    QWidget#body, QWidget#content, QScrollArea {{ background:transparent; }}
    QFrame#tools {{ background:transparent; border-bottom:1px solid {soft_line}; }}
    QFrame#tabs {{ background:transparent; border:0; }}
    QFrame#glassPanel {{ background:transparent; border:1px solid {soft_line}; border-radius:{RADIUS_XL}px; }}
    QFrame#surface, QListWidget, QDialog, QDialog QScrollArea > QWidget,
    QDialog QScrollArea > QWidget > QWidget, QFileDialog QTreeView, QFileDialog QListView {{
        background:{c['panel']}; color:{c['text']};
    }}
    QListWidget, QFileDialog QAbstractItemView {{
        selection-background-color:{c['hover']}; selection-color:{c['text']};
    }}
    QFrame#rule {{ background:{c['line']}; max-height:1px; }}
    QLabel#muted, QLabel#caption {{ color:{c['dim']}; }}
    QLabel#caption {{ font-size:11px; font-weight:700; }}
    QLabel#accent {{ color:{c['accent']}; font-size:11px; font-weight:700; }}
    QLabel#wordmark {{ font-size:22px; font-weight:700; }}
    QLabel#heading {{ {font_style(PAGE_TITLE)} }}
    QLabel#heroTitle {{ font-size:28px; font-weight:650; }}
    QLabel#featureTitle {{ font-size:21px; font-weight:650; }}
    QLabel#lyric {{ font-size:17px; font-weight:650; }}
    QLabel#section {{ font-size:18px; font-weight:600; }}
    QLabel#strong {{ font-weight:700; }}
    QLabel#trackTitle {{ {font_style(TRACK_TITLE)} }}
    QLabel#trackMeta {{ {font_style(TRACK_META)} color:{c['dim']}; }}
    QLabel#tertiary {{ {font_style(TERTIARY)} color:{c['dim']}; }}
    QLabel#mono {{ font-family:{mono}; {font_style(READOUT)} color:{c['dim']}; }}
    QPushButton {{ background:{c['raised']}; border:1px solid {surface_edge}; padding:{scale-4}px 12px; border-radius:{RADIUS_MD}px; {font_style(CONTROL)} }}
    QPushButton:hover {{ background:{c['hover']}; }}
    QLineEdit:focus {{ border:1px solid {c['accent']}; }}
    QPushButton:disabled {{ color:{c['dim']}; }}
    QPushButton#primary {{ background:{c['accent']}; border:1px solid transparent; color:{c['on_accent']}; }}
    QPushButton#primary:hover {{ border:1px solid {c['text']}; }}
    QPushButton#flat, QPushButton#nav, QPushButton#tab, QPushButton#icon {{ background:transparent; border:1px solid transparent; }}
    QPushButton#trackLink {{ text-align:left; border-radius:0; background:transparent; border:1px solid transparent; padding:0; {font_style(TRACK_TITLE)} }}
    QPushButton#trackLink:hover, QPushButton#trackLink[keyboardFocus="true"] {{ color:{c['accent']}; border:0; border-radius:0; }}
    QPushButton#flat, QPushButton#tab {{ color:{c['dim']}; }}
    QPushButton#flat[readout="true"] {{ font-family:{mono}; {font_style(READOUT)} }}
    QPushButton#nav {{ padding:{scale-3}px 10px; text-align:left; color:{c['dim']}; {font_style(NAVIGATION)} }}
    QPushButton#tab {{ padding:{scale-4}px 5px; }}
    QPushButton#nav[chosen="true"], QPushButton#tab[chosen="true"] {{ background:{active_control}; color:{c['accent']}; border:1px solid transparent; }}
    QPushButton#icon[chosen="true"] {{ background:{c['raised']}; color:{c['accent']}; border-color:{c['line']}; }}
    QPushButton#flat:hover, QPushButton#nav:hover, QPushButton#tab:hover, QPushButton#icon:hover {{ background:{c['hover']}; color:{c['text']}; }}
    QPushButton[keyboardFocus="true"], QPushButton#flat[keyboardFocus="true"], QPushButton#nav[keyboardFocus="true"],
    QPushButton#tab[keyboardFocus="true"], QPushButton#icon[keyboardFocus="true"], QPushButton#primary[keyboardFocus="true"] {{ border-color:{c['accent']}; }}
    QPushButton#tab:pressed, QPushButton#nav:pressed, QPushButton#icon:pressed {{ background:{active_control}; }}
    QPushButton#primary:pressed {{ background:{play_shadow}; }}
    QPushButton#primary:disabled {{ background:{c['raised']}; color:{c['dim']}; }}
    QPushButton#icon {{ padding:0; }}
    QPushButton#icon[transportToggle="true"][chosen="true"] {{ background:{active_control}; border-color:{c['accent']}; }}
    QPushButton#icon[windowClose="true"]:hover {{ background:{close_hover}; }}
    QPushButton#round {{ background:{c['accent']}; border:2px solid transparent; padding:0; border-radius:{full_radius(40, 40):g}px; }}
    QPushButton#round:hover, QPushButton#round[keyboardFocus="true"] {{ border-color:{c['accent']}; border-top-color:{c['rim']}; outline:0; }}
    QPushButton#round:pressed {{ background:{play_shadow}; border-color:{surface_edge}; }}
    QPushButton#round:disabled {{ background:{c['raised']}; }}
    QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {{ background:{c['raised']}; border:1px solid {surface_edge}; border-radius:{RADIUS_MD}px; padding:7px 10px; selection-background-color:{c['accent']}; selection-color:{c['on_accent']}; }}
    QComboBox {{ padding-right:25px; combobox-popup:0; {font_style(CONTROL)} }}
    QComboBox::drop-down {{ width:24px; border:0; }}
    QComboBox::down-arrow, QSpinBox::up-arrow, QSpinBox::down-arrow {{ width:0; height:0; }}
    QSpinBox {{ padding-right:22px; }}
    QSpinBox::up-button, QSpinBox::down-button {{ subcontrol-origin:border; width:20px; border:0; }}
    QSpinBox::up-button {{ subcontrol-position:top right; }}
    QSpinBox::down-button {{ subcontrol-position:bottom right; }}
    QFrame#choiceShell {{ background:transparent; border:0; }}
    QListView#choicePopup, QMenu {{ background:{c['panel']}; border:1px solid {c['line']}; border-radius:{RADIUS_LG}px; padding:5px; color:{c['text']}; outline:0; }}
    QMenu::item {{ padding:7px 23px 7px 13px; border-radius:{RADIUS_SM}px; }}
    QMenu::item:selected {{ background:{c['hover']}; color:{c['text']}; }}
    QMenu::item:disabled {{ color:{c['dim']}; }}
    QMenu::separator {{ background:{soft_line}; height:1px; margin:4px 8px; }}
    QWidget#settingsPage, QTabWidget, QTabWidget::pane {{ background:transparent; border:0; }}
    QTabBar::tab {{ background:transparent; color:{c['dim']}; border:1px solid transparent; border-radius:{full_radius(1000, QFontMetrics(role_font(CONTROL, text_scale)).height()+18):g}px; margin:0 3px; padding:8px 12px; {font_style(CONTROL)} }}
    QTabBar::tab:selected {{ color:{c['accent']}; background:{c['raised']}; border-color:{surface_edge}; }}
    QTabBar::tab:hover {{ background:{c['hover']}; }}
    QTabBar::scroller {{ width:66px; }}
    QTabBar QToolButton {{ background:{c['panel']}; color:{c['text']}; border:1px solid {soft_line}; border-radius:{RADIUS_SM}px; }}
    QTabBar QToolButton:hover {{ background:{c['hover']}; }}
    QTabBar QToolButton:disabled {{ color:{c['dim']}; }}
    QCheckBox {{ spacing:9px; }}
    QCheckBox::indicator {{ background:{c['raised']}; border:1px solid {c['line']}; border-radius:{RADIUS_XS}px; width:15px; height:15px; }}
    QListWidget#navigationChoices::indicator {{ background:transparent; border:none; width:16px; height:16px; }}
    QHeaderView {{ background:{c['panel']}; }}
    QHeaderView::section {{ background:{c['panel']}; color:{c['dim']}; border:0; border-bottom:1px solid {c['line']}; padding:8px 9px; font-size:11px; font-weight:700; }}
    QTableView {{ background:{c['rail']}; alternate-background-color:{blend(c["rail"], c["panel"], .44).name()}; border:1px solid {soft_line}; border-radius:{RADIUS_LG}px; outline:0; gridline-color:transparent; selection-background-color:{c['hover']}; selection-color:{c['text']}; }}
    QTableView::item {{ padding-left:9px; padding-right:9px; border:0; }}
    QListWidget {{ border:1px solid {soft_line}; border-radius:{RADIUS_LG}px; outline:0; }}
    QListWidget::item {{ padding:8px; border-radius:{RADIUS_SM}px; }}
    QListWidget#trackLyrics::item {{ padding:9px 12px; font-size:16px; font-weight:640; }}
    QListWidget::item:selected {{ color:{c['text']}; background:{c['hover']}; }}
    QListWidget#collectionList::item:focus {{ border:1px solid {c['accent']}; }}
    QScrollArea {{ border:0; }} QScrollBar:vertical {{ background:transparent; width:8px; }}
    QScrollBar::handle:vertical {{ background:{c['line']}; border-radius:3px; min-height:32px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width:0; height:0; }}
    QSplitter::handle {{ background:transparent; }}
    QSlider::groove:horizontal {{ height:4px; border-radius:{full_radius(4, 4):g}px; background:{c['line']}; }}
    QSlider::sub-page:horizontal {{ background:{c['accent']}; border-radius:{full_radius(4, 4):g}px; }}
    QSlider::handle:horizontal {{ background:{c['accent']}; width:9px; border-radius:{full_radius(9, 10):g}px; margin:-3px 0; }}
    QSlider:focus {{ border:1px solid {c['accent']}; border-radius:{RADIUS_XS}px; }}
    QSlider:disabled::handle {{ background:{c['line']}; }}
    QToolTip {{ background:{c['panel']}; color:{c['text']}; border:1px solid {c['line']}; padding:5px; }}
    """
    return re.sub(r"font-size:(\d+)px", lambda m: f"font-size:{scaled_text(int(m[1]), text_scale)}px", sheet)


def blend(base, tint, strength):
    first, second = QColor(base), QColor(tint)
    return QColor(*(round(start + (end - start) * strength)
                    for start, end in zip(first.getRgb()[:3], second.getRgb()[:3])))


def soft_artwork(path):
    reader = QImageReader(str(path))
    size = reader.size()
    if not size.isValid():
        return QPixmap()
    reader.setScaledSize(size.scaled(QSize(22, 22), Qt.AspectRatioMode.KeepAspectRatio).expandedTo(QSize(1, 1)))
    source = reader.read()
    return QPixmap.fromImage(source)


def paint_cover(painter, bounds, photo):
    if bounds.isEmpty() or photo.isNull():
        return
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    source = QRectF(photo.rect())
    scale = max(bounds.width() / source.width(), bounds.height() / source.height())
    crop = QRectF(0, 0, bounds.width() / scale, bounds.height() / scale)
    crop.moveCenter(source.center())
    painter.drawPixmap(bounds, photo, crop)


class Canvas(QWidget):
    """Quiet ambient color behind the main panels."""

    def __init__(self, colors):
        super().__init__()
        self.colors = colors
        self.radius = 0
        self.backdrop_key = None
        self.backdrop = QPixmap()

    def set_backdrop(self, path):
        if path == self.backdrop_key:
            return
        self.backdrop_key = path
        self.backdrop = soft_artwork(path) if path else QPixmap()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        bounds = self.rect()
        if self.radius:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            shape = QPainterPath()
            shape.addRoundedRect(QRectF(bounds), self.radius, self.radius)
            painter.setClipPath(shape)
        base = QColor(self.colors["bg"])
        painter.fillRect(bounds, base)
        if not self.backdrop.isNull() and bounds.width() and bounds.height():
            paint_cover(painter, QRectF(bounds), self.backdrop)
            base.setAlpha(181 if _luminance(base) > .5 else 184)
            painter.fillRect(bounds, base)
            return
        if self.colors["bg"] == "#000000":
            return
        radius = max(bounds.width() * .68, 1)
        wash = QRadialGradient(QPointF(bounds.width() * .45, -bounds.height() * .06), radius)
        wash.setColorAt(0, blend(base, self.colors["canvas"], .36))
        wash.setColorAt(1, base)
        painter.fillRect(bounds, wash)


class PageFade:
    """Reveal the current page without an image of the previous page."""

    def __init__(self, host):
        self.host = host
        self.motion = None

    def clear(self):
        if self.motion:
            self.motion.stop()
            self.motion.deleteLater()
            self.motion = None
            self.host.setGraphicsEffect(None)

    def show(self, enabled):
        self.clear()
        if not enabled or not self.host.isVisible():
            return
        effect = QGraphicsOpacityEffect(self.host)
        self.host.setGraphicsEffect(effect)
        self.motion = QPropertyAnimation(effect, b"opacity", self.host)
        self.motion.setDuration(145)
        self.motion.setStartValue(.86)
        self.motion.setEndValue(1.0)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.motion.finished.connect(self.clear)
        self.motion.start()


class GlassPanel(QFrame):
    """Artwork-tinted depth and a soft highlight on custom desktop surfaces."""

    def __init__(self, colors, *, radius=RADIUS_XL, bright=False, vertical=False, floating=False, opacity=255):
        super().__init__()
        self.colors = colors
        self.radius = radius
        self.bright = bright
        self.vertical = vertical
        self.floating = floating
        self.opacity = opacity
        self.tint = QColor(colors["tint"])
        self.target_tint = self.tint
        self.tint_motion = None

    def set_tint(self, color, animate=False):
        color = QColor(color)
        base = self.colors["rail" if self.vertical else "panel"]
        surface = blend(base, color, .12 if self.bright else .05)
        if not color.isValid() or min(contrast(surface, self.colors[k]) for k in ("text", "dim", "accent")) < 4.5:
            color = QColor("#734bdb" if _luminance(base) > .5 else "#bca5ff")
        if color == self.target_tint:
            return
        self.target_tint = color
        if self.tint_motion:
            self.tint_motion.stop()
        if not animate or not self.isVisible():
            self.apply_tint(color)
            return
        if not self.tint_motion:
            self.tint_motion = QVariantAnimation(self)
            self.tint_motion.setDuration(240)
            self.tint_motion.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.tint_motion.valueChanged.connect(self.apply_tint)
        self.tint_motion.setStartValue(self.tint)
        self.tint_motion.setEndValue(color)
        self.tint_motion.start()

    def apply_tint(self, color):
        self.tint = color
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = 4 if self.floating else .6
        box = QRectF(self.rect()).adjusted(inset, .7, -inset, -inset - .7)
        if box.isEmpty():
            return
        base = self.colors["rail" if self.vertical else "panel"]
        surface = QLinearGradient(box.topLeft(), box.bottomRight())
        for position, amount in ((0, .12 if self.bright else .05), (1, .015)):
            color = blend(base, self.tint, amount)
            color.setAlpha(self.opacity)
            surface.setColorAt(position, color)
        painter.setBrush(surface)
        painter.setPen(QPen(blend(base, self.colors["line"], .55), 1))
        radius = radius_for(box, self.radius)
        painter.drawRoundedRect(box, radius, radius)


# Normal, custom icons use the same 24-unit artwork grid.
LINES = {
    "home": [[(3,11),(12,4),(21,11)],[(5,10),(5,21),(10,21),(10,15),(14,15),(14,21),(19,21),(19,10)]],
    "music": [[(9,18),(9,6),(20,3),(20,15)],[(9,9),(20,6)]],
    "albums": [[(6,3),(20,3),(20,17)],[(3,6),(17,6),(17,21),(3,21),(3,6)]],
    "folder": [[(3,6),(9,6),(12,9),(21,9),(21,19),(3,19),(3,6)]],
    "genre": [[(4,4),(12,4),(21,13),(13,21),(4,12),(4,4)]],
    "queue": [[(4,5),(20,5)],[(4,10),(20,10)],[(4,15),(13,15)],[(15,15),(20,18),(15,21),(15,15)]],
    "lyrics": [[(5,4),(19,4),(19,17),(11,17),(7,21),(7,17),(5,17),(5,4)],[(8,8),(16,8)],[(8,12),(16,12)]],
    "plus": [[(12,5),(12,19)],[(5,12),(19,12)]],
    "minus": [[(5,12),(19,12)]],
    "close": [[(6,6),(18,18)],[(18,6),(6,18)]],
    "minimize": [[(6,12),(18,12)]],
    "maximize": [[(6,6),(18,6),(18,18),(6,18),(6,6)]],
    "restore": [[(5,9),(15,9),(15,19),(5,19),(5,9)],[(9,9),(9,5),(19,5),(19,15),(15,15)]],
    "back": [[(15,5),(8,12),(15,19)]],
    "forward": [[(9,5),(16,12),(9,19)]],
    "leftpanel": [[(3,5),(21,5),(21,19),(3,19),(3,5)],[(9,5),(9,19)]],
    "rightpanel": [[(3,5),(21,5),(21,19),(3,19),(3,5)],[(15,5),(15,19)]],
    "full": [[(3,9),(3,3),(9,3)],[(15,3),(21,3),(21,9)],[(3,15),(3,21),(9,21)],[(15,21),(21,21),(21,15)]],
    "prev": [[(5,5),(5,19)]],
    "next": [[(19,5),(19,19)]],
    "pause": [[(9,6),(9,18)],[(15,6),(15,18)]],
    "shuffle": [[(3,6),(7,6),(16,18),(21,18)],[(17,14),(21,18),(17,22)],[(3,18),(7,18),(9,15)],[(14,9),(16,6),(21,6)],[(17,2),(21,6),(17,10)]],
    "repeat": [[(3,10),(3,6),(20,6)],[(17,3),(20,6),(17,9)],[(21,14),(21,18),(4,18)],[(7,15),(4,18),(7,21)]],
    "volume": [[(3,9),(7,9),(12,5),(12,19),(7,15),(3,15),(3,9)],[(15,9),(17,12),(15,15)],[(18,6),(21,12),(18,18)]],
    "mute": [[(3,9),(7,9),(12,5),(12,19),(7,15),(3,15),(3,9)],[(16,9),(21,15)],[(21,9),(16,15)]],
    "device": [[(3,5),(21,5),(21,16),(3,16),(3,5)],[(12,16),(12,20)],[(7,20),(17,20)]],
    "grid": [[(4,4),(10,4),(10,10),(4,10),(4,4)],[(14,4),(20,4),(20,10),(14,10),(14,4)],[(4,14),(10,14),(10,20),(4,20),(4,14)],[(14,14),(20,14),(20,20),(14,20),(14,14)]],
    "list": [[(4,6),(20,6)],[(4,12),(20,12)],[(4,18),(20,18)]],
    "settings": [[(4,6),(20,6)],[(4,12),(20,12)],[(4,18),(20,18)],[(8,3),(8,9)],[(15,9),(15,15)],[(10,15),(10,21)]],
    "equalizer": [[(4,11),(4,15)],[(8,6),(8,18)],[(12,3),(12,21)],[(16,8),(16,16)],[(20,10),(20,14)]],
    "pin": [[(6,5),(19,5),(16,8),(16,12),(19,16),(6,16),(9,12),(9,8),(6,5)],[(12.5,16),(12.5,21)]],
    "search": [[(15,15),(20,20)]],
    "online": [[(3,12),(21,12)]],
    "history": [[(12,7),(12,12),(16,15)],[(2,5),(2,10),(7,10)]],
    "up": [[(5,14),(12,7),(19,14)]],
    "down": [[(5,10),(12,17),(19,10)]],
    "explore": [[(12, 2), (22, 12), (12, 22), (2, 12), (12, 2)], [(15, 9), (13, 13), (9, 15), (11, 11), (15, 9)]],
    "more": [],
    "artist": [],
}


def icon(name, color, size=20):
    return _icon(name, QColor(color).rgba(), size)


@lru_cache(maxsize=256)
def _icon(name, rgba, size):
    color = QColor.fromRgba(rgba)
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 12, size / 12)
    pen = QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    for line in LINES.get("repeat" if name == "repeat-one" else name, ()):
        p.drawPolyline(QPolygonF([QPointF(*point) for point in line]))
    if name == "repeat-one":
        p.drawPolyline(QPolygonF([QPointF(10, 10), QPointF(12.5, 8.5), QPointF(12.5, 15.5)]))
    if name in ("play", "prev", "next"):
        vertices = {"play": [(8,5),(19,12),(8,19)], "prev": [(17,6),(7,12),(17,18)], "next": [(7,6),(17,12),(7,18)]}
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(*point) for point in vertices[name]]))
    if name == "search":
        p.drawEllipse(QRectF(3.5, 3.5, 13, 13))
    if name == "online":
        p.drawEllipse(QRectF(3, 3, 18, 18))
        p.drawEllipse(QRectF(8, 3, 8, 18))
    if name == "music":
        p.drawEllipse(QRectF(4, 16, 5, 4))
        p.drawEllipse(QRectF(15, 13, 5, 4))
    if name == "genre":
        p.drawPoint(QPointF(8, 8))
    if name in ("heart", "heart-filled"):
        path = QPainterPath(QPointF(12, 20))
        path.cubicTo(10, 18, 3, 13, 3, 8)
        path.cubicTo(3, 4, 8, 2, 12, 7)
        path.cubicTo(16, 2, 21, 4, 21, 8)
        path.cubicTo(21, 13, 14, 18, 12, 20)
        if name == "heart-filled":
            p.setBrush(color)
        p.drawPath(path)
    if name == "history":
        p.drawArc(QRectF(2, 3, 19, 18), 185 * 16, 335 * 16)
    if name == "artist":
        p.drawEllipse(QRectF(8, 3, 8, 8))
        p.drawArc(QRectF(4, 13, 16, 13), 0, 180 * 16)
    if name == "more":
        p.setBrush(QColor(color))
        for x in (5, 12, 19):
            p.drawEllipse(QPointF(x, 12), 1, 1)
    p.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


def label(value="", style=""):
    widget = QLabel(value)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if style:
        widget.setObjectName(style)
    return widget


class ElidedLabel(QLabel):
    def __init__(self, value, style):
        super().__init__()
        self.full_text = value
        self.setObjectName(style)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setToolTip(value)
        self.setAccessibleName(value)

    def set_full_text(self, text):
        self.full_text = text
        self.setToolTip(text)
        self.setAccessibleName(text)
        self.setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, event):
        self.setText(self.fontMetrics().elidedText(self.full_text, Qt.TextElideMode.ElideRight, self.width()))
        super().resizeEvent(event)


class FittedLabel(QLabel):
    def __init__(self, value, style):
        super().__init__(value)
        self.setObjectName(style)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def fitted_font(self):
        font = self.font()
        metrics = QFontMetrics(font)
        available = max(1, self.contentsRect().width() - 2)
        if metrics.horizontalAdvance(self.text()) > available:
            size = font.pixelSize() if font.pixelSize() > 0 else metrics.height()
            while size > 1 and QFontMetrics(font).horizontalAdvance(self.text()) > available:
                size -= 1
                font.setPixelSize(size)
        return font

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setFont(self.fitted_font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.contentsRect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.text())
        painter.end()


def fit_pill(widget):
    # Updating a stylesheet on every horizontal resize would invalidate the whole layout.
    radius = int(radius_for(widget.rect()))
    if getattr(widget, "_radius", None) != radius:
        widget._radius = radius
        selector = "QLineEdit" if isinstance(widget, QLineEdit) else "QPushButton#" + widget.objectName()
        widget.setStyleSheet(f"{selector} {{border-radius:{radius}px;}}")


class SearchEdit(QLineEdit):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        fit_pill(self)


def control_palette(widget):
    # Qt stylesheets can replace the inherited palette with the platform default.
    while widget.parentWidget() and not hasattr(widget, "control_colors"):
        widget = widget.parentWidget()
    return getattr(widget, "control_colors", None) or widget.palette()


class CheckBox(QCheckBox):
    """Use the actual style indicator rectangle for wrapped and single-line labels."""
    def paintEvent(self, event):
        super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        rect = QRectF(self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, self))
        painter = QPainter(self)
        paint_check(painter, rect, self.checkState(), control_palette(self), self.isEnabled(), self.hasFocus())


def paint_check(painter, rect, state, palette, enabled, focused):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if not enabled:
        painter.setOpacity(.55)
    if focused:
        painter.setPen(palette.highlight().color())
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), 5, 5)
    if state == Qt.CheckState.Unchecked:
        painter.setPen(blend(palette.button().color(), palette.windowText().color(), .4))
        painter.setBrush(palette.button())
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(palette.highlight())
    painter.drawRoundedRect(rect, 4, 4)
    if state != Qt.CheckState.Unchecked:
        painter.translate(rect.topLeft())
        painter.scale(rect.width()/16, rect.height()/16)
        painter.setPen(QPen(palette.highlightedText().color(), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if state == Qt.CheckState.PartiallyChecked:
            painter.drawLine(4, 8, 12, 8)
        else:
            painter.drawLine(4, 8, 7, 11)
            painter.drawLine(7, 11, 12, 5)
    painter.restore()


class CheckItemDelegate(QStyledItemDelegate):
    """Keep native list selection and check hit testing, including Space."""
    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget or self.parent()
        rect = widget.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, opt, widget)
        super().paint(painter, option, index)
        if rect.isValid():
            paint_check(painter, QRectF(rect), opt.checkState, control_palette(widget),
                        bool(opt.state & QStyle.StateFlag.State_Enabled),
                        bool(opt.state & QStyle.StateFlag.State_HasFocus))


class SettingsTabs(QTabBar):
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = control_palette(self)
        for i in range(self.count()):
            opt = QStyleOptionTab()
            self.initStyleOption(opt, i)
            rect = QRectF(self.tabRect(i)).adjusted(3, 1, -3, -1)
            selected = i == self.currentIndex()
            if selected or opt.state & QStyle.StateFlag.State_MouseOver:
                painter.setBrush(palette.button())
                painter.setPen(palette.highlight().color() if selected and self.hasFocus()
                               else palette.alternateBase().color())
                radius = radius_for(rect)
                painter.drawRoundedRect(rect, radius, radius)
            painter.setPen(palette.highlight().color() if selected else palette.windowText().color())
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.tabText(i))


class FocusButton(QPushButton):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.objectName() in ("primary", "tab"):
            fit_pill(self)


    def paintEvent(self, event):
        if self.objectName() not in ("icon", "round", "primary"):
            super().paintEvent(event)
            return
        painter = QStylePainter(self)
        options = QStyleOptionButton()
        self.initStyleOption(options)
        self.paint_button(painter, options)

    def paint_button(self, painter, options):
        shaped = self.objectName() in ("nav", "tab", "primary", "icon", "round")
        if shaped:
            bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            role = RADIUS_MD if self.objectName() == "nav" else RADIUS_FULL
            radius = radius_for(bounds, role)
            path = QPainterPath()
            path.addRoundedRect(bounds, radius, radius)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.save()
            painter.setClipPath(path)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, options)
        if shaped:
            painter.restore()
            focus = self.property("keyboardFocus")
            if focus or (self.property("chosen") and self.objectName() == "icon"):
                palette = self.palette()
                edge = palette.color(QPalette.ColorRole.Highlight) if focus else blend(
                    palette.color(QPalette.ColorRole.Button), palette.color(QPalette.ColorRole.ButtonText), .15)
                if focus and self.objectName() in ("primary", "round"):
                    edge = palette.color(QPalette.ColorRole.ButtonText)
                painter.setPen(QPen(edge, 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)

    def show_keyboard_focus(self, active):
        if bool(self.property("keyboardFocus")) != active:
            self.setProperty("keyboardFocus", active)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.show_keyboard_focus(event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                                   Qt.FocusReason.ShortcutFocusReason))

    def focusOutEvent(self, event):
        self.show_keyboard_focus(False)
        super().focusOutEvent(event)

    def mousePressEvent(self, event):
        self.show_keyboard_focus(False)
        super().mousePressEvent(event)


class AlbumCard(FocusButton):
    """The cover is the tile. Add a surface only on hover or keyboard focus."""

    def __init__(self, colors):
        super().__init__()
        self.colors = colors
        self.setMouseTracking(True)

    def paintEvent(self, event):
        focus = self.property("keyboardFocus")
        if not focus and not self.underMouse():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(self.colors["hover"]))
        painter.setPen(QPen(QColor(self.colors["accent"]), 1) if focus else Qt.PenStyle.NoPen)
        bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        radius = radius_for(bounds, RADIUS_LG)
        painter.drawRoundedRect(bounds, radius, radius)


class NavButton(FocusButton):
    def paintEvent(self, event):
        painter = QStylePainter(self)
        options = QStyleOptionButton()
        self.initStyleOption(options)
        allowance = self.iconSize().width() + 6 if not self.icon().isNull() else 0
        padding = {"trackLink": 2, "tab": 8}.get(self.objectName(), 20)
        options.text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                                    max(0, self.width() - allowance - padding))
        if self.objectName() == "trackLink":
            active = self.isEnabled() and (self.underMouse() or self.property("keyboardFocus"))
            palette = control_palette(self)
            painter.setPen(palette.highlight().color() if active else palette.buttonText().color())
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, options.text)
            if active:
                y = min(self.height()-1, (self.height()+self.fontMetrics().height())//2)
                painter.drawLine(0, y, self.fontMetrics().horizontalAdvance(options.text), y)
            return
        self.paint_button(painter, options)


def rule():
    line = QFrame()
    line.setObjectName("rule")
    line.setFixedHeight(1)
    return line


def chosen(button, value):
    if button.property("chosen") != value:
        button.setProperty("chosen", value)
        button.style().unpolish(button)
        button.style().polish(button)


def button(title, action, *, style="", picture=None, color="#a5abba", size=32):
    button_type = NavButton if style in ("nav", "tab", "trackLink") else FocusButton
    widget = button_type(title if style not in ("icon", "round") else "")
    if style == "nav":
        widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        widget.setToolTip(title)
    if style == "tab":
        widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        widget.setToolTip(title)
    if style:
        widget.setObjectName(style)
    if picture:
        widget.setIcon(icon(picture, color))
        widget.setIconSize(QSize(ICON_EDGE, ICON_EDGE))
    if style in ("icon", "round"):
        widget.setFixedSize(size, size)
        fit_pill(widget)
        widget.setToolTip(title)
    widget.setAccessibleName(title)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(action)
    return widget


def menu_anchor(button):
    return QCursor.pos() if button.underMouse() else button.mapToGlobal(button.rect().bottomLeft())


def stack(parent=None, *, horizontal=False, margins=0, spacing=0):
    layout = QHBoxLayout(parent) if horizontal else QVBoxLayout(parent)
    if isinstance(margins, int):
        margins = (margins,) * 4
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


class PlayerMenu(QMenu):
    def __init__(self, parent, title=""):
        super().__init__(title, parent)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def addMenu(self, title):
        submenu = PlayerMenu(self, title)
        super().addMenu(submenu)
        return submenu


def paint_chevron(painter, center, color, direction=1):
    x, y = center.x(), center.y()
    painter.setPen(QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawPolyline(QPolygonF((QPointF(x - 3.8, y - 1.9 * direction), QPointF(x, y + 1.9 * direction),
                                   QPointF(x + 3.8, y - 1.9 * direction))))


class ChoiceDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        item = QStyleOptionViewItem(option)
        item.rect = option.rect.adjusted(3, 1, -3, -1)
        highlight = item.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        if highlight:
            colors = item.palette
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(blend(colors.color(QPalette.ColorRole.Base), colors.color(QPalette.ColorRole.Highlight), .18))
            painter.drawRoundedRect(QRectF(item.rect), RADIUS_SM, RADIUS_SM)
            painter.restore()
        item.rect.adjust(5, 0, -5, 0)
        item.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus)
        super().paint(painter, item, index)

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(max(size.height() + 7, 23))
        size.setWidth(size.width() + 16)
        return size


class ChoiceBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(8)
        view = QListView()
        view.setObjectName("choicePopup")
        view.setMouseTracking(True)
        self.setView(view)
        self.setItemDelegate(ChoiceDelegate(view))
        popup = view.window()
        popup.setObjectName("choiceShell")
        popup.setFrameShape(QFrame.Shape.NoFrame)
        popup.layout().setContentsMargins(0, 0, 0, 0)
        popup.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def paintEvent(self, event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        style = self.style()
        combo = QStyle.ComplexControl.CC_ComboBox
        field = style.subControlRect(combo, option, QStyle.SubControl.SC_ComboBoxEditField, self)
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.TextElideMode.ElideRight, field.width())
        rect = style.subControlRect(combo, option, QStyle.SubControl.SC_ComboBoxArrow, self)
        painter = QStylePainter(self)
        painter.drawComplexControl(combo, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_chevron(painter, rect.center(), self.palette().color(QPalette.ColorRole.ButtonText))


class NumberField(QSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for control, direction in ((QStyle.SubControl.SC_SpinBoxUp, -1), (QStyle.SubControl.SC_SpinBoxDown, 1)):
            rect = self.style().subControlRect(QStyle.ComplexControl.CC_SpinBox, option, control, self)
            if not rect.isEmpty():
                paint_chevron(painter, rect.center(), self.palette().color(QPalette.ColorRole.ButtonText), direction)


class ResizeGrip(QWidget):
    def __init__(self, parent, edges, cursor):
        super().__init__(parent)
        self.edges = edges
        self.setCursor(cursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.window().windowHandle().startSystemResize(self.edges):
            event.accept()
        else:
            super().mousePressEvent(event)


class WindowChrome(QWidget):
    """App-level window controls and native drag and resize targets."""

    def __init__(self, window, canvas):
        super().__init__(canvas)
        self.host = window
        self.drag_start = None
        self.mask_geometry = None
        row = stack(self, horizontal=True, margins=(0, 0, 6, 0), spacing=2)
        row.addStretch()
        self.minimize = window.control("Minimize window", "minimize", window.showMinimized, size=30)
        self.maximize = window.control("Maximize window", "maximize", self.toggle_maximize, size=30)
        self.close_button = window.control("Close window", "close", window.close, size=30)
        self.close_button.setProperty("windowClose", True)
        for item in (self.minimize, self.maximize, self.close_button):
            row.addWidget(item)

        edge = Qt.Edge
        cursor = Qt.CursorShape
        self.grips = [
            ResizeGrip(canvas, edges, shape) for edges, shape in (
                (edge.LeftEdge, cursor.SizeHorCursor), (edge.RightEdge, cursor.SizeHorCursor),
                (edge.TopEdge, cursor.SizeVerCursor), (edge.BottomEdge, cursor.SizeVerCursor),
                (edge.TopEdge | edge.LeftEdge, cursor.SizeFDiagCursor),
                (edge.TopEdge | edge.RightEdge, cursor.SizeBDiagCursor),
                (edge.BottomEdge | edge.LeftEdge, cursor.SizeBDiagCursor),
                (edge.BottomEdge | edge.RightEdge, cursor.SizeFDiagCursor),
            )
        ]
        canvas.installEventFilter(self)

    def toggle_maximize(self):
        if self.host.isMaximized():
            self.host.showNormal()
        else:
            self.host.showMaximized()

    def sync(self):
        fullscreen = self.host.isFullScreen()
        maximized = self.host.isMaximized()
        self.setVisible(not fullscreen)
        name = self.host.text("Restore window" if maximized else "Maximize window")
        self.maximize.setIcon(icon("restore" if maximized else "maximize", self.host.colors()["text"]))
        self.maximize.setAccessibleName(name)
        self.maximize.setToolTip(name)
        close_name = self.host.text("Send Stoctave to the notification area" if self.host.can_close_to_tray() else "Close window")
        self.close_button.setAccessibleName(close_name)
        self.close_button.setToolTip(close_name)
        for grip in self.grips:
            grip.setVisible(not (fullscreen or maximized))
        self.place_grips()
        self.update_shape()

    def update_shape(self):
        canvas = self.parentWidget()
        radius = 0 if self.host.isMaximized() or self.host.isFullScreen() else RADIUS_XL
        if canvas.radius != radius:
            canvas.radius = radius
            canvas.update()
        if QGuiApplication.platformName() == "offscreen":
            return
        handle = self.host.windowHandle()
        geometry = int(handle.winId()) if handle else 0, self.host.size(), radius
        if geometry == self.mask_geometry:
            return
        self.mask_geometry = geometry
        if not radius:
            self.host.clearMask()
            return
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(self.host.rect()), radius, radius)
        self.host.setMask(QRegion(outline.toFillPolygon().toPolygon()))

    def place_grips(self):
        width, height = self.parentWidget().size().toTuple()
        edge, corner = 6, 13
        areas = (
            (0, corner, edge, height - 2 * corner), (width - edge, corner, edge, height - 2 * corner),
            (corner, 0, width - 2 * corner, edge), (corner, height - edge, width - 2 * corner, edge),
            (0, 0, corner, corner), (width - corner, 0, corner, corner),
            (0, height - corner, corner, corner), (width - corner, height - corner, corner, corner),
        )
        for grip, area in zip(self.grips, areas):
            grip.setGeometry(*area)
            grip.raise_()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.place_grips()
            self.update_shape()
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_start = event.globalPosition().toPoint()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag_start is not None and event.buttons() & Qt.MouseButton.LeftButton:
            offset = event.globalPosition().toPoint() - self.drag_start
            if offset.manhattanLength() >= QApplication.startDragDistance():
                self.drag_start = None
                self.host.windowHandle().startSystemMove()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.drag_start = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_start = None
            self.toggle_maximize()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)


class Artwork:
    def __init__(self, directory):
        self.directory = directory
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.ambient_art = OrderedDict()
        self.tint = "#65d9bc"
        self.base = "#101112"

    def set_theme(self, colors):
        if (self.tint, self.base) != (colors["tint"], colors["bg"]):
            self.tint, self.base = colors["tint"], colors["bg"]
            self.cache.clear()
            self.cache_bytes = 0

    def get(self, key, title, size, ratio=1.0):
        physical = max(1, round(size * ratio))
        token = key, title if not key else "", physical, ratio
        if token in self.cache:
            self.cache.move_to_end(token)
            return self.cache[token]
        pixmap = self._render(key, title, physical, ratio)
        pixmap.setDevicePixelRatio(ratio)
        cost = pixmap.width() * pixmap.height() * 4
        if cost <= 8_388_608:
            self.cache[token] = pixmap
            self.cache_bytes += cost
        while len(self.cache) > 128 or self.cache_bytes > 25_165_824:
            _, evicted = self.cache.popitem(last=False)
            self.cache_bytes -= evicted.width() * evicted.height() * 4
        return pixmap

    def ambient_assets(self, key):
        if not key:
            return None, None
        if key not in self.ambient_art:
            self.ambient_art[key] = self.render_ambilight(key)
            if len(self.ambient_art) > 96:
                self.ambient_art.popitem(last=False)
        self.ambient_art.move_to_end(key)
        return self.ambient_art[key]

    def render_ambilight(self, key):
        reader = QImageReader(str(self.directory / key))
        size = reader.size()
        if not size.isValid():
            return None, None
        scale = 14 / min(size.width(), size.height())
        if max(size.width(), size.height()) * scale > 100:
            return None, None
        reader.setScaledSize(QSize(round(size.width() * scale), round(size.height() * scale)))
        image = reader.read()
        if image.isNull():
            return None, None
        edge = min(image.width(), image.height())
        image = image.copy((image.width() - edge) // 2, (image.height() - edge) // 2, edge, edge)
        tiny = QRectF(image.rect())
        color = image.scaled(1, 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation).pixelColor(0, 0)

        # Extend the artwork pixels themselves across the padding. The corner pixels
        # match both adjacent strips, so the color stays continuous around the cover.
        boundary, pad = 80, 9
        right = boundary - pad
        inside = right - pad
        pixels = QImage(boundary, boundary, QImage.Format.Format_ARGB32_Premultiplied)
        pixels.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixels)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(QRectF(pad, pad, inside, inside), image, tiny)
        sides = (
            (QRectF(pad, 0, inside, pad), QRectF(0, 0, edge, 1), (pad, pad, pad, 1)),
            (QRectF(right, pad, pad, inside), QRectF(edge - 1, 0, 1, edge), (right, pad, boundary - 1, pad)),
            (QRectF(pad, right, inside, pad), QRectF(0, edge - 1, edge, 1), (pad, right, pad, boundary - 1)),
            (QRectF(0, pad, pad, inside), QRectF(0, 0, 1, edge), (pad, pad, 1, pad)),
        )
        corners = (
            (0, 0, pad, pad, 0, 0), (right, 0, right, pad, edge - 1, 0),
            (right, right, right, right, edge - 1, edge - 1), (0, right, pad, right, 0, edge - 1),
        )
        for rect, source, _ in sides:
            painter.drawImage(rect, image, source)
        for left, top, _, _, sx, sy in corners:
            painter.fillRect(QRectF(left, top, pad, pad), image.pixelColor(sx, sy))
        painter.end()

        mask = QImage(boundary, boundary, QImage.Format.Format_ARGB32_Premultiplied)
        mask.fill(Qt.GlobalColor.transparent)
        painter = QPainter(mask)
        painter.fillRect(QRectF(pad, pad, inside, inside), QColor(255, 255, 255, 145))

        def fade(gradient):
            for position, alpha in ((0., 145), (.33, 73), (.66, 19), (1., 0)):
                gradient.setColorAt(position, QColor(255, 255, 255, alpha))
            return gradient

        for rect, _, coords in sides:
            painter.fillRect(rect, fade(QLinearGradient(*coords)))
        for left, top, cx, cy, _, _ in corners:
            painter.fillRect(QRectF(left, top, pad, pad), fade(QRadialGradient(QPointF(cx, cy), pad - 1)))
        painter.end()

        painter = QPainter(pixels)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        painter.drawImage(0, 0, mask)
        painter.end()
        return color, QPixmap.fromImage(pixels)

    def ambient(self, key):
        color, _ = self.ambient_assets(key)
        return blend(self.tint, color, .72) if color else QColor(self.tint)

    def _render(self, key, title, size, ratio):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        path = QPainterPath()
        bounds = QRectF(0, 0, size, size)
        radius = radius_for(bounds, ratio * (RADIUS_SM if size / ratio <= 56 else RADIUS_MD))
        path.addRoundedRect(bounds, radius, radius)
        p.setClipPath(path)
        image = None
        if key:
            reader = QImageReader(str(self.directory / key))
            dimensions = reader.size()
            if dimensions.isValid():
                ratio = size / min(dimensions.width(), dimensions.height())
                if max(dimensions.width(), dimensions.height()) * ratio < size * 5:
                    reader.setScaledSize(QSize(max(1, round(dimensions.width() * ratio)), max(1, round(dimensions.height() * ratio))))
                    image = reader.read()
        if image is not None and not image.isNull():
            p.drawImage((size - image.width()) // 2, (size - image.height()) // 2, image)
        else:
            strength = hashlib.blake2s(title.encode(), digest_size=1).digest()[0] / 255 if title else .4
            gradient = QLinearGradient(0, size, size, 0)
            gradient.setColorAt(0, blend(self.base, self.tint, .16))
            gradient.setColorAt(1, blend(self.base, self.tint, .34 + .20 * strength))
            p.fillRect(pixmap.rect(), gradient)
            p.setPen(QPen(QColor(235, 243, 255, 29), max(1, size / 240)))
            center = QPointF(size * .58, size * .46)
            for i in range(1, 11):
                radius = size * (.108 + .032 * i)
                p.drawEllipse(center, radius, radius)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(234, 242, 255, 130))
            p.drawEllipse(center, size * .03, size * .03)
            if title:
                font = p.font()
                font.setBold(True)
                font.setPixelSize(max(9, round(size * .33)))
                p.setFont(font)
                p.setPen(QColor("#221936" if _luminance(self.base) > .5 else "#faf8ff"))
                p.drawText(bounds, Qt.AlignmentFlag.AlignCenter, "".join(w[0] for w in title.split()[:2]).upper())
        p.end()
        return pixmap

    def collage(self, tracks, size):
        unique = list(dict.fromkeys((track.artwork, track.album or track.title) for track in tracks))[:4]
        if len(unique) < 2:
            return self.widget(*(unique[0] if unique else ("", "")), size=size)
        image = QPixmap(size, size)
        image.fill(QColor(self.base))
        painter = QPainter(image)
        painter.setClipRect(0, 0, size, size)
        gap = 3
        cell = (size - gap) // 2
        for i in range(4):
            artwork, title = unique[i % len(unique)]
            painter.drawPixmap((i % 2) * (cell + gap), (i // 2) * (cell + gap), self.get(artwork, title, cell))
        painter.end()
        picture = label()
        picture.setPixmap(image)
        picture.setFixedSize(size, size)
        return picture

    def widget(self, key="", title="", size=40, *, ambient=False, circle=False):
        return CoverLabel(self, key, title, size, ambient, circle)


class CoverLabel(QLabel):
    def __init__(self, artwork, key, title, size, ambient=False, circle=False):
        super().__init__()
        self.artwork = artwork
        self.key = key
        self.title = title
        self.rendered = None
        self.ambient = ambient
        self.circle = circle
        self.glow = None
        self.glow_padding = 0
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(size, size)

    def set_cover(self, key, title):
        self.key, self.title = key, title
        self.refresh_cover()

    def set_square(self, size):
        if self.width() != size or self.height() != size:
            self.setFixedSize(size, size)

    def refresh_cover(self):
        state = self.key, self.title, min(self.width(), self.height()), self.devicePixelRatioF()
        if state != self.rendered and state[2] > 0:
            self.rendered = state
            self.glow = self.artwork.ambient_assets(self.key)[1] if self.ambient else None
            self.glow_padding = max(4, min(56, round(state[2] * .115))) if self.glow else 0
            self.setPixmap(self.artwork.get(state[0], state[1], max(1, state[2] - 2 * self.glow_padding), state[3]))

    def paintEvent(self, event):
        if self.circle:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = QPainterPath()
            path.addEllipse(QRectF(self.rect()))
            painter.setClipPath(path)
            if pixmap := self.pixmap():
                paint_cover(painter, QRectF(self.rect()), pixmap)
            return
        if self.glow:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(QRectF(self.rect()), self.glow, QRectF(self.glow.rect()))
            painter.end()
        super().paintEvent(event)

    def event(self, event):
        result = super().event(event)
        if hasattr(self, "rendered") and event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.DevicePixelRatioChange):
            self.refresh_cover()
        return result


class ActionGrid(QWidget):
    """Keep groups of text controls usable on narrow and enlarged layouts."""

    def __init__(self, controls, *, columns=3, compact=False):
        super().__init__()
        self.controls = controls
        for control in controls:
            if control.objectName() in ("tab", "nav"):
                control.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.maximum_columns = min(len(controls), columns)
        self.columns = 0
        self.compact = compact
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(5)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.reflow(self.maximum_columns)

    def minimumSizeHint(self):
        return QSize(0, self.grid.minimumSize().height())

    def reflow(self, columns):
        if self.columns == columns:
            return
        for control in self.controls:
            self.grid.removeWidget(control)
        if self.compact:
            self.grid.setColumnStretch(self.columns, 0)
            self.grid.setColumnStretch(columns, 1)
        for index, control in enumerate(self.controls):
            self.grid.addWidget(control, index // columns, index % columns)
        self.columns = columns
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit(event.size().width())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "grid"):
            self.fit(self.width())

    def fit(self, width):
        for columns in range(self.maximum_columns, 0, -1):
            if self.objectName() == "tabs" and columns == 3:
                continue  # Four library choices wrap into balanced pairs.
            sizes = [max(control.sizeHint().width() for control in self.controls[index::columns])
                     for index in range(columns)]
            if columns == 1 or sum(sizes) + (columns - 1) * self.grid.spacing() <= width:
                self.reflow(columns)
                break


class AlbumDetailLayout(QWidget):
    """Move the cover at the layout breakpoint while leaving the track view in place."""

    def __init__(self, header, cover, text_scale, genre=""):
        super().__init__()
        self.cover = cover
        self.breakpoint = max(680, scaled_text(510, text_scale))
        self.wide = None
        self.art = QWidget()
        artwork = stack(self.art, spacing=3)
        artwork.addWidget(cover)
        if genre:
            note = ElidedLabel(genre, "tertiary")
            note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            artwork.addWidget(note)
        self.columns = stack(self, horizontal=True, spacing=15)
        main = QWidget()
        self.tracks = stack(main, spacing=9)
        self.columns.addWidget(main, 1)
        hero = QWidget()
        self.header = stack(hero, horizontal=True, spacing=11)
        self.header.addWidget(header, 1)
        self.tracks.addWidget(hero)
        self.reflow(0)

    def reflow(self, width):
        wide = width >= self.breakpoint
        if wide != self.wide:
            if self.wide is not None:
                (self.columns if self.wide else self.header).removeWidget(self.art)
            if wide:
                self.columns.addWidget(self.art, 0, Qt.AlignmentFlag.AlignTop)
            else:
                self.header.insertWidget(0, self.art, 0, Qt.AlignmentFlag.AlignTop)
            self.wide = wide
        edge = min(254, round(width * .26)) if wide else max(50, min(85, round(width * .17)))
        if edge != self.cover.width():
            self.cover.set_square(edge)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow(event.size().width())


class CollectionRow(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        # The row widget draws the label. The model text still supports type-ahead.
        option.text = ""


class AlbumGrid(QWidget):
    def __init__(self, tiles, preferred):
        super().__init__()
        self.tiles = tiles
        self.grid_limit = 272
        # A child's new minimum height can resize its parent synchronously.
        # Apply only the latest viewport width, outside the resize stack.
        self.layout_timer = QTimer(self)
        self.layout_timer.setSingleShot(True)
        self.layout_timer.timeout.connect(lambda: self.reflow(self.width()))
        self.preferred = preferred
        self.edge = None
        self.columns = 0
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(2 * SPACE)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.reflow(0)

    def minimumSizeHint(self):
        return QSize(0, self.grid.minimumSize().height())

    def reflow(self, width):
        gap = self.grid.spacing()
        columns = min(len(self.tiles), 12, max(1, (width + gap) // (self.preferred + gap)))
        if columns != self.columns:
            self.setMaximumWidth(self.grid_limit * columns + gap * (columns - 1) if columns == len(self.tiles)
                                 else 16_777_215)
            for tile, _ in self.tiles:
                self.grid.removeWidget(tile)
            for index in range(max(columns, self.columns)):
                self.grid.setColumnStretch(index, int(index < columns))
            for index, (tile, _) in enumerate(self.tiles):
                self.grid.addWidget(tile, index // columns, index % columns)
            self.columns = columns
        edge = max(48, min(256, (width - gap * (columns - 1)) // columns - 16))
        edge = edge // 4 * 4
        if self.edge == edge:
            return
        self.edge = edge
        for tile, cover in self.tiles:
            cover.set_square(edge)
            tile.setMinimumHeight(edge + 24 + tile.fontMetrics().height() * 2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout_timer.start(0)


class TransportSlider(QSlider):
    """A Qt slider with exact pointer positioning and an optional track envelope."""

    def __init__(self, colors, *, timeline=False, motion_enabled=lambda: True):
        super().__init__(Qt.Orientation.Horizontal)
        self.colors = colors
        self.timeline = timeline
        self.peaks = ()
        self.muted = False
        self.shape_key = None
        self.waveform_alpha = 0.0
        self.waveform_hovered = False
        self.waveform_keyboard = False
        if timeline:
            self.motion_enabled = motion_enabled
            self.waveform_fade = QVariantAnimation(self)
            self.waveform_fade.setEasingCurve(QEasingCurve.Type.InOutQuad)
            self.waveform_fade.valueChanged.connect(self.set_waveform_alpha)
            self.sliderPressed.connect(self.fade_waveform)
            self.sliderReleased.connect(self.fade_waveform)
        self.setMinimumWidth(56)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_peaks(self, peaks):
        if peaks != self.peaks:
            changed = bool(peaks) != bool(self.peaks)
            self.peaks = peaks
            self.shape_key = None
            if self.timeline and changed:
                self.fade_waveform()
            self.update()

    def set_waveform_alpha(self, value):
        self.waveform_alpha = value
        self.update()

    def fade_waveform(self):
        visible = self.waveform_hovered or self.waveform_keyboard or self.isSliderDown()
        target = float(bool(visible and self.peaks))
        self.waveform_fade.stop()
        if self.waveform_alpha == target:
            return
        if not self.peaks or not self.motion_enabled():
            self.set_waveform_alpha(target)
            return
        self.waveform_fade.setDuration(150 if target else 180)
        self.waveform_fade.setStartValue(self.waveform_alpha)
        self.waveform_fade.setEndValue(target)
        self.waveform_fade.start()

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.timeline:
            self.waveform_hovered = True
            self.fade_waveform()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self.timeline:
            self.waveform_hovered = False
            self.fade_waveform()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if self.timeline:
            self.waveform_keyboard = event.reason() in (
                Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason)
            self.fade_waveform()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self.timeline:
            self.waveform_keyboard = False
            self.fade_waveform()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self.timeline:
            self.waveform_hovered = False
            self.waveform_keyboard = False
            self.waveform_fade.stop()
            self.set_waveform_alpha(0.0)

    def set_muted(self, muted):
        if muted != self.muted:
            self.muted = muted
            self.update()

    def track(self):
        return QRectF(7, 2, max(1, self.width() - 14), self.height() - 4)

    def position_at(self, x):
        track = self.track()
        offset = round(max(0, min(track.width(), x - track.left())))
        reverse = self.invertedAppearance() != self.isRightToLeft()
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), offset, round(track.width()), reverse)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setSliderDown(True)
            self.setSliderPosition(self.position_at(event.position().x()))
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.setSliderPosition(self.position_at(event.position().x()))
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.isSliderDown() and event.button() == Qt.MouseButton.LeftButton:
            self.setSliderPosition(self.position_at(event.position().x()))
            self.setSliderDown(False)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.UngrabMouse and self.isSliderDown():
            self.setSliderPosition(self.value())
            self.setSliderDown(False)
        if event.type() == QEvent.Type.ToolTip and self.timeline and self.maximum() > self.minimum():
            QToolTip.showText(event.globalPos(), clock(self.position_at(event.pos().x())), self)
            return True
        return super().event(event)

    def waveform_shape(self, track):
        reverse = self.invertedAppearance() != self.isRightToLeft()
        key = (track.width(), track.height(), reverse)
        if key != self.shape_key:
            path = QPainterPath()
            count = min(len(self.peaks), max(1, round(track.width() / 3)))
            step = track.width() / count
            width = min(2.4, step * .64)
            length = len(self.peaks)
            for i in range(count):
                start = i * length // count
                end = (i + 1) * length // count
                level = max(self.peaks[start:end])
                if level < 0:  # Unplayed part of a finite network stream.
                    continue
                axis = track.center().y()
                height = 1 + level * max(1, axis - track.top() - 3)
                x = track.left() + ((count - i - 1 if reverse else i) + .5) * step
                path.addRoundedRect(QRectF(x - width / 2, axis - 2 - height, width, height), 1, 1)
                path.addRoundedRect(QRectF(x - width / 2, axis + 2, width, height), 1, 1)
            self.shape = path
            self.shape_key = key
        return self.shape

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = self.track()
        span = round(track.width())
        reverse = self.invertedAppearance() != self.isRightToLeft()
        position = QStyle.sliderPositionFromValue(self.minimum(), self.maximum(), self.sliderPosition(), span, reverse)
        x = track.left() + position
        y = track.center().y()
        inactive = QColor(self.colors["line"])
        active = QColor(self.colors["accent"])
        if self.muted:
            active = QColor(self.colors["dim"])
        painter.setPen(Qt.PenStyle.NoPen)
        width = span - position if reverse else position
        left = x if reverse else track.left()
        if self.peaks and self.waveform_alpha:
            shape = self.waveform_shape(track)
            painter.save()
            painter.setOpacity(.8 * self.waveform_alpha)
            painter.fillPath(shape, blend(self.colors["dim"], self.colors["rail"], .34))
            if width:
                painter.setClipRect(QRectF(left, 0, width, self.height()))
                painter.fillPath(shape, active)
            painter.restore()
        height = 2.5 if self.timeline else 5
        painter.setBrush(inactive)
        painter.drawRoundedRect(QRectF(track.left(), y - height / 2, span, height), height / 2, height / 2)
        if width:
            painter.setBrush(active)
            painter.drawRoundedRect(QRectF(left, y - height / 2, width, height), height / 2, height / 2)
        if self.isEnabled():
            painter.setBrush(active)
            painter.setPen(QPen(QColor(self.colors["rail"]), 1.5))
            painter.drawEllipse(QPointF(x, y), 4.4, 4.4)
        if self.hasFocus():
            painter.setPen(QPen(active, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 6, 6)


def spectrum_levels(values):
    """Map both displays to the same bounded dB reference and smooth neighboring bands."""
    peaks = tuple(max(0., min(1., (float(value) + 74) / 62)) for value in values)
    return tuple((peaks[max(0, i - 1)] + 6 * peak + peaks[min(i + 1, len(peaks) - 1)]) / 8
                 for i, peak in enumerate(peaks))


class AudioTrace(QWidget):
    """Most recent frame only. No timer or interpolation."""
    def __init__(self, mode, colors):
        super().__init__()
        self.mode = mode
        self.accent = QColor(colors["accent"])
        self.base = QColor(colors["line"])
        self.values = ()

    def update_levels(self, values):
        if self.values != values:
            self.values = values
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width()-4, self.height()-4
        painter.translate(2, 2)
        if self.mode == "vu":
            for i, value in enumerate((self.values or (-80, -80))[:2]):
                height = h / 2 - 5
                y = i * h / 2 + 2
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(self.base)
                painter.drawRoundedRect(QRectF(0, y, w, height), height/2, height/2)
                width = w * min(1., max(0., (value+60)/60))
                painter.setBrush(self.accent)
                radius = full_radius(width, height)
                painter.drawRoundedRect(QRectF(0, y, width, height), radius, radius)
        else:
            painter.setPen(self.base)
            painter.drawLine(0, int(h/2), w, int(h/2))
            if len(self.values) > 1:
                painter.setPen(QPen(self.accent, 1.5))
                painter.drawPolyline(QPolygonF([QPointF(i*w/(len(self.values)-1), (1-value)*h/2)
                                               for i, value in enumerate(self.values)]))


class Spectrum(QWidget):
    def __init__(self, accent, base, *, mirrored=False, motion_enabled=lambda: True):
        super().__init__()
        self.accent = QColor(accent)
        self.base = QColor(base)
        self.mirrored = mirrored
        self.motion_enabled = motion_enabled
        self.levels = ()
        self.display_levels = ()
        self.start_levels = self.target_levels = ()
        self.last_draw = 0.
        self.opacity = 1.
        self.interpolation = QVariantAnimation(self)
        self.interpolation.setDuration(100)
        self.interpolation.setStartValue(0.)
        self.interpolation.setEndValue(1.)
        self.interpolation.valueChanged.connect(self.blend_levels)

    def update_levels(self, values):
        if values == self.levels:
            return
        self.levels = values
        self.interpolation.stop()
        self.opacity = 1.
        self.target_levels = spectrum_levels(values)
        if not values and self.display_levels and self.isVisible() and self.motion_enabled():
            self.start_levels = self.display_levels
            self.interpolation.setDuration(540)
            self.interpolation.start()
            return
        self.interpolation.setDuration(100)
        if not self.isVisible() or not self.motion_enabled() or not values:
            self.display_levels = self.target_levels
            if self.isVisible():
                self.update()
            return
        if len(self.display_levels) == len(self.target_levels):
            self.start_levels = self.display_levels
        else:
            self.start_levels = (0.,) * len(self.target_levels)
        self.display_levels = self.start_levels
        self.interpolation.start()

    def blend_levels(self, progress):
        now = monotonic()
        if progress < 1 and now - self.last_draw < .032:
            return
        if not self.levels:
            fall = max(0., 1 - progress / .65) ** 2
            self.opacity = min(1., (1 - progress) / .35)
            self.display_levels = tuple(level * fall for level in self.start_levels) if progress < 1 else ()
        else:
            self.display_levels = tuple(start + (target - start) * progress
                                        for start, target in zip(self.start_levels, self.target_levels))
        self.last_draw = now
        self.update()

    def hideEvent(self, event):
        self.interpolation.stop()
        self.display_levels = self.target_levels
        super().hideEvent(event)

    def paintEvent(self, event):
        if not self.display_levels:
            return
        painter = QPainter(self)
        painter.setOpacity(self.opacity)
        if self.mirrored and not self.levels:
            line = QColor(self.accent)
            line.setAlpha(40)
            painter.setPen(line)
            painter.drawLine(0, self.height()//2, self.width(), self.height()//2)
        if self.mirrored:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            x_center, y_center = self.width() / 2, self.height() / 2
            count = min(16, len(self.display_levels))
            step = x_center / count
            for index in range(count):
                start, end = index * len(self.display_levels) // count, (index + 1) * len(self.display_levels) // count
                peak = max(self.display_levels[start:end])
                height = peak * (y_center * .84)
                if height <= 1:
                    continue
                color = QColor(self.accent)
                color.setAlpha(round(47 * (1 - .66 * index / count)))
                painter.setPen(QPen(color, max(1.0, min(3, step * .43)), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                offset = (index + .5) * step
                for x in (x_center - offset, x_center + offset):
                    painter.drawLine(QPointF(x, y_center - height), QPointF(x, y_center + height))
            return
        painter.setPen(self.base)
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.accent)
        for index, value in enumerate(self.display_levels):
            step = self.width() / len(self.display_levels)
            height = value * (self.height() - 1)
            painter.drawRect(QRectF(index * step, self.height() - height, max(1, step - 2), height))
        painter.end()


class QueueArtwork(QStyledItemDelegate):
    def __init__(self, parent, art, size, text_scale):
        super().__init__(parent)
        self.art, self.size = art, size
        self.title_font = role_font(TRACK_TITLE, text_scale)
        self.credit_font = role_font(TRACK_META, text_scale)
        self.title_metrics = QFontMetrics(self.title_font)
        self.credit_metrics = QFontMetrics(self.credit_font)

    def sizeHint(self, option, index):
        return QSize(0, max(self.size + 12, self.title_metrics.height() + self.credit_metrics.height() + 14))

    def paint(self, painter, option, index):
        display = index.data(QUEUE_DISPLAY)
        if not display:
            super().paint(painter, option, index)
            return
        artwork, title, credit = display
        rect = option.rect.adjusted(6, 3, -6, -3)
        if rect.isEmpty():
            return
        painter.save()
        painter.setClipRect(rect)
        palette = option.palette
        highlighted = bool(option.state & QStyle.StateFlag.State_Selected)
        if highlighted or option.state & QStyle.StateFlag.State_MouseOver:
            shade = blend(palette.color(QPalette.ColorRole.Base),
                          palette.color(QPalette.ColorRole.Highlight), .19 if highlighted else .10)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade)
            painter.drawRoundedRect(QRectF(rect), RADIUS_SM, RADIUS_SM)
        if self.size:
            cover = self.art.get(artwork, title, self.size, painter.device().devicePixelRatioF())
            painter.drawPixmap(rect.x() + 4, rect.center().y() - self.size // 2, cover)
        text = rect.adjusted(self.size + 12 if self.size else 5, 0, -5, 0)
        y = rect.center().y() - (self.title_metrics.height() + self.credit_metrics.height() + 2) // 2
        for value, role, font, metrics in (
            (title, QPalette.ColorRole.Text, self.title_font, self.title_metrics),
            (credit, QPalette.ColorRole.PlaceholderText, self.credit_font, self.credit_metrics),
        ):
            painter.setFont(font)
            painter.setPen(palette.color(role))
            painter.drawText(text.x(), y + metrics.ascent(),
                             metrics.elidedText(value, Qt.TextElideMode.ElideRight, max(0, text.width())))
            y += metrics.height() + 2
        painter.restore()


class EdgeScroll(QTimer):
    """Keep custom drop targets moving while the pointer rests near an edge."""
    def __init__(self, view):
        super().__init__(view)
        self.setInterval(40)
        self.timeout.connect(self.advance)

    def follow(self, point):
        self.point = point
        view = self.parent()
        self.direction = -1 if point.y() < 18 else 1 if point.y() >= view.viewport().height() - 18 else 0
        if not self.direction:
            self.stop()
        elif not self.isActive():
            self.start()

    def advance(self):
        view = self.parent()
        if not view.isVisible():
            self.stop()
            return
        bar = view.verticalScrollBar()
        step = 12 if view.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel else 1
        old = bar.value()
        bar.setValue(old + self.direction * step)
        if bar.value() != old:
            view.drag_target(self.point)
        else:
            self.stop()


class QueueList(QListWidget):
    tracks_dropped = Signal(list, int)
    rows_dropped = Signal(int)
    move_selected = Signal(int)
    remove_selected = Signal()
    undo = Signal()

    def __init__(self, art=None, cover_size=34, *, text_scale=100):
        super().__init__()
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.drop_row = None
        self.edge_scroll = EdgeScroll(self)
        if art is not None:
            self.setItemDelegate(QueueArtwork(self, art, cover_size, text_scale))
            self.setUniformItemSizes(True)
            self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

    def selection_rows(self):
        return sorted(self.row(item) for item in self.selectedItems())

    def startDrag(self, supported_actions):
        if self.selectedItems():
            data = QMimeData()
            data.setData("application/x-stoctave-queue-rows", b"")
            drag = QDrag(self)
            drag.setMimeData(data)
            drag.exec(Qt.DropAction.MoveAction)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Undo):
            self.undo.emit()
        elif event.key() == Qt.Key.Key_Delete:
            self.remove_selected.emit()
        elif event.modifiers() == Qt.KeyboardModifier.AltModifier and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.move_selected.emit(-1 if event.key() == Qt.Key.Key_Up else 1)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def drop_action(self, event):
        if event.source() is self:
            return Qt.DropAction.MoveAction
        if isinstance(event.source(), TrackTable) and event.mimeData().hasFormat(TRACK_DRAG):
            return Qt.DropAction.CopyAction
        return Qt.DropAction.IgnoreAction

    def dragEnterEvent(self, event):
        action = self.drop_action(event)
        if action != Qt.DropAction.IgnoreAction:
            event.setDropAction(action)
            event.accept()

    def dragMoveEvent(self, event):
        action = self.drop_action(event)
        if action == Qt.DropAction.IgnoreAction:
            return
        point = event.position().toPoint()
        self.edge_scroll.follow(point)
        self.drag_target(point)
        event.setDropAction(action)
        event.accept()

    def drag_target(self, point):
        item = self.itemAt(point)
        row = self.count() if item is None else self.row(item) + (
            point.y() > self.visualItemRect(item).center().y())
        self.set_drop_row(row)

    def dragLeaveEvent(self, event):
        self.edge_scroll.stop()
        self.set_drop_row(None)
        super().dragLeaveEvent(event)

    def marker_y(self, row):
        if row < self.count():
            return self.visualItemRect(self.item(row)).top()
        return self.visualItemRect(self.item(row - 1)).bottom() if row else 1

    def set_drop_row(self, row):
        if row == self.drop_row:
            return
        previous, self.drop_row = self.drop_row, row
        for marker in (previous, row):
            if marker is not None:
                self.viewport().update(0, self.marker_y(marker) - 2, self.viewport().width(), 5)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.drop_row is not None:
            y = self.marker_y(self.drop_row)
            painter = QPainter(self.viewport())
            painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight), 2))
            painter.drawLine(1, y, self.viewport().width() - 2, y)

    def dropEvent(self, event):
        action = self.drop_action(event)
        row = self.count() if self.drop_row is None else self.drop_row
        self.edge_scroll.stop()
        self.set_drop_row(None)
        if action == Qt.DropAction.MoveAction:
            event.setDropAction(action)
            event.accept()
            self.rows_dropped.emit(row)
        elif action == Qt.DropAction.CopyAction:
            data = json.loads(bytes(event.mimeData().data(TRACK_DRAG)))
            event.setDropAction(action)
            event.accept()
            self.tracks_dropped.emit(data, row)


# Qt asks for multiple roles per visible cell on every scroll. Resolve these once.
_TextAlignmentRole = Qt.ItemDataRole.TextAlignmentRole
_FontRole = Qt.ItemDataRole.FontRole
_DisplayRole = Qt.ItemDataRole.DisplayRole
_ForegroundRole = Qt.ItemDataRole.ForegroundRole
_ToolTipRole = Qt.ItemDataRole.ToolTipRole
_DecorationRole = Qt.ItemDataRole.DecorationRole


class TrackModel(QAbstractTableModel):
    columns = ("#", "TITLE", "ARTIST", "ALBUM", "TIME")

    def __init__(self, reader, artwork, colored, *, limit=None, active=None, translate=lambda text: text,
                 album_view=False, show_track_credit=True, text_scale=100):
        super().__init__()
        self.reader = reader
        self.artwork = artwork
        self.colors = colored
        self.limit = limit
        self.active = active
        self.translate = translate
        self.album_view = album_view
        self.show_track_credit = show_track_credit
        self.list_mode = False
        self.inks = {role: QColor(colored[role]) for role in ("text", "dim", "accent")}
        self.cover_size = max(24, min(42, scaled_text(29, text_scale)))
        meta = role_font(TRACK_META, text_scale)
        self.fonts = (role_font(TERTIARY, text_scale, MONO_FAMILIES),
                      role_font(TRACK_TITLE, text_scale), meta, meta, role_font(READOUT, text_scale, MONO_FAMILIES))
        self.pages = OrderedDict()
        if limit is not None:
            first = self.reader(0, limit)
            self.pages[0] = first
            self.total = len(first)
        else:
            self.total = self.reader(0, 0, count=True)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.total

    def columnCount(self, parent=QModelIndex()):
        return len(self.columns)

    def flags(self, index):
        flags = super().flags(index)
        return flags | Qt.ItemFlag.ItemIsDragEnabled if index.isValid() else flags

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return self.translate(self.columns[section])
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return self.alignment(section)
        return None

    @staticmethod
    @lru_cache(maxsize=5)
    def alignment(column):
        horizontal = (Qt.AlignmentFlag.AlignHCenter if column == 0 else
                      Qt.AlignmentFlag.AlignRight if column == 4 else Qt.AlignmentFlag.AlignLeft)
        return int(horizontal | Qt.AlignmentFlag.AlignVCenter)

    def move_station(self, tracks, source, target, track):
        # The station reader and activation handler share this list.
        root = QModelIndex()
        self.beginMoveRows(root, source, source, root, target + int(source < target))
        tracks.pop(source)
        tracks.insert(target, track)
        for page in tuple(self.pages):
            if min(source, target) // PAGE <= page <= max(source, target) // PAGE:
                del self.pages[page]
        self.endMoveRows()

    def track_at(self, row):
        if not 0 <= row < self.total:
            return None
        page = row // PAGE
        if page not in self.pages:
            self.pages[page] = self.reader(page * PAGE, PAGE)
            if len(self.pages) > 6:
                self.pages.popitem(last=False)
        if len(self.pages) > 1:
            self.pages.move_to_end(page)
        tracks = self.pages[page]
        return tracks[row % PAGE] if row % PAGE < len(tracks) else None

    def data(self, index, role=_DisplayRole):
        if not index.isValid():
            return None
        col = index.column()
        if role == _TextAlignmentRole:
            return self.alignment(col)
        if role == _FontRole:
            return self.fonts[col]
        if role not in (_DisplayRole, _ForegroundRole, _ToolTipRole) and (
                col != 1 or role != _DecorationRole):
            return None
        track = self.track_at(index.row())
        if track is None:
            return None
        if role == _DisplayRole:
            match col:
                case 0:
                    if self.album_view and track.disc and track.number:
                        return f"{track.disc}·{track.number:02d}"
                    return str(track.number if self.album_view and track.number else index.row() + 1)
                case 1:
                    if track.missing:
                        status = self.translate("File missing" if track.missing == 1 else "Location unavailable")
                        return f"{track.title} · {status}"
                    if self.list_mode and track.artist:
                        return f"{track.title}  ·  {track.credit}"
                    return track.title
                case 2:
                    artist = track.artist or self.translate("Unknown artist")
                    return f"{artist} · {track.server_name}" if track.server_name else artist
                case 3:
                    return track.album or self.translate("Unknown album")
                case 4:
                    return self.translate("Live") if track.live else clock(track.duration)
        if role == _DecorationRole and col == 1:
            view = self.parent()
            ratio = view.devicePixelRatioF() if isinstance(view, QWidget) else 1.
            return self.artwork.get(track.artwork, track.album or track.title, self.cover_size, ratio)
        if role == _ForegroundRole:
            return self.inks["accent" if track.id == self.active and col <= 1 else "text" if col == 1 else "dim"]
        if role == _ToolTipRole:
            if track.missing:
                status = self.translate("File missing" if track.missing == 1 else "Location unavailable")
                return f"{status}\n{track.path}"
            return track.server_name if track.server_id else track.path
        return None

    def set_active(self, key):
        old = self.active
        self.active = key
        if old == key:
            return
        changed = [page * PAGE + i for page, tracks in self.pages.items()
                   for i, track in enumerate(tracks) if track.id in (old, key)]
        for row in changed:
            self.dataChanged.emit(self.index(row, 0), self.index(row, 1))


class TrackRowDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        table = self.parent()
        hovered = table.hover_row == index.row()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if not (hovered or selected):
            super().paint(painter, option, index)
            return
        model = index.model()
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        styled.state &= ~(QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected)
        styled.features &= ~QStyleOptionViewItem.ViewItemFeature.Alternate
        styled.backgroundBrush = QBrush()
        area = QRectF(3, styled.rect.y() + 2, max(0, table.viewport().width() - 6), max(0, styled.rect.height() - 4))
        painter.save()
        painter.setClipRect(styled.rect, Qt.ClipOperation.IntersectClip)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(model.colors["hover" if selected else "raised"]))
        painter.drawRoundedRect(area, area.height() / 2, area.height() / 2)
        track = model.track_at(index.row()) if hovered and index.column() == 0 else None
        if track and not track.missing and table.transport_enabled:
            center = QRectF(styled.rect).center()
            painter.setBrush(QColor(model.colors["hover"]))
            painter.drawEllipse(center, 13, 13)
            active = table.playing and track.id == model.active
            icon("pause" if active else "play", model.colors["accent"]).paint(painter, styled.rect.center().x() - 8,
                                                                              styled.rect.center().y() - 8, 16, 16)
        else:
            table.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, table)
        painter.restore()


class TrackTable(QTableView):
    transport_requested = Signal(int)

    def __init__(self):
        super().__init__()
        self.hover_row = -1
        self.playing = False
        self.transport_enabled = False
        self.transport_press = -1
        self.setMouseTracking(True)
        self.setItemDelegate(TrackRowDelegate(self))

    def repaint_row(self, row):
        if (model := self.model()) and 0 <= row < model.rowCount():
            self.viewport().update(0, self.rowViewportPosition(row), self.viewport().width(), self.rowHeight(row))

    def hover_at(self, point):
        row = self.rowAt(point.y()) if self.viewport().rect().contains(point) else -1
        if row != self.hover_row:
            previous, self.hover_row = self.hover_row, row
            self.repaint_row(previous)
            self.repaint_row(row)

    def mouseMoveEvent(self, event):
        self.hover_at(event.position().toPoint())
        super().mouseMoveEvent(event)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.Leave and self.hover_row != -1:
            previous, self.hover_row = self.hover_row, -1
            self.repaint_row(previous)
        return super().viewportEvent(event)

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        if self.hover_row >= 0:
            self.hover_at(self.viewport().mapFromGlobal(QCursor.pos()))

    def set_playing(self, playing):
        if self.playing != playing:
            self.playing = playing
            self.repaint_row(self.hover_row)

    def transport_row(self, event):
        if not self.transport_enabled or event.button() != Qt.MouseButton.LeftButton or event.modifiers():
            return -1
        index = self.indexAt(event.position().toPoint())
        if index.column() == 0 and (track := self.model().track_at(index.row())) and not track.missing:
            return index.row()
        return -1

    def mousePressEvent(self, event):
        self.transport_press = self.transport_row(event)
        if self.transport_press >= 0:
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        row, self.transport_press = self.transport_press, -1
        if row < 0:
            super().mouseReleaseEvent(event)
        else:
            if self.transport_row(event) == row:
                self.transport_requested.emit(row)
            event.accept()

    def mouseDoubleClickEvent(self, event):
        if self.transport_row(event) >= 0:
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def fit_rows(self):
        # The header inherits the final font and style only after insertion.
        self.ensurePolished()
        QTimer.singleShot(0, self, self.fit_visible_rows)
        heading = self.horizontalHeader().sizeHint().height()
        self.setFixedHeight(heading + 2 * self.frameWidth()
                            + self.verticalHeader().defaultSectionSize() * self.model().rowCount())

    def fit_visible_rows(self):
        if self.isVisible():
            self.setFixedHeight(self.height() - self.viewport().height() + self.verticalHeader().length())

    reorder_station = None
    edge_scroll = None

    def drag_target(self, point):
        self.hover_at(point)

    def dragLeaveEvent(self, event):
        if self.edge_scroll:
            self.edge_scroll.stop()
        super().dragLeaveEvent(event)


    def keyPressEvent(self, event):
        if (self.reorder_station and event.modifiers() == Qt.KeyboardModifier.AltModifier
                and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)):
            self.reorder_station(self.currentIndex().row(), -1 if event.key() == Qt.Key.Key_Up else 1)
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        if self.reorder_station and event.source() is self and event.mimeData().hasFormat("application/x-stoctave-station-row"):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self.reorder_station and event.source() is self and event.mimeData().hasFormat("application/x-stoctave-station-row"):
            point = event.position().toPoint()
            self.hover_at(point)
            self.edge_scroll.follow(point)
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if self.reorder_station and event.source() is self and event.mimeData().hasFormat("application/x-stoctave-station-row"):
            self.edge_scroll.stop()
            target = self.rowAt(int(event.position().y()))
            source = self.model().track_at(self.station_row)
            if target >= 0 and source and source.id == self.station_id:
                event.acceptProposedAction()
                self.reorder_station(self.station_row, target-self.station_row)
            return
        super().dropEvent(event)

    def startDrag(self, supported_actions):
        rows = sorted(index.row() for index in self.selectionModel().selectedRows())
        if self.reorder_station and len(rows) == 1:
            if self.edge_scroll is None:
                self.edge_scroll = EdgeScroll(self)
            self.station_row = rows[0]
            self.station_id = self.model().track_at(self.station_row).id
            data = QMimeData()
            data.setData("application/x-stoctave-station-row", str(rows[0]).encode())
            drag = QDrag(self)
            drag.setMimeData(data)
            drag.exec(Qt.DropAction.MoveAction)
            return
        ids = [track.id for row in rows if (track := self.model().track_at(row)) and not track.live]
        if ids:
            data = QMimeData()
            data.setData(TRACK_DRAG, json.dumps(ids).encode("ascii"))
            drag = QDrag(self)
            drag.setMimeData(data)
            drag.exec(Qt.DropAction.CopyAction)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), RADIUS_MD, RADIUS_MD)
        self.setMask(QRegion(clip.toFillPolygon().toPolygon()))
        width = self.viewport().width()
        model = self.model()
        # The title gets first use of the space after the number and duration.
        # Scale thresholds with the actual metadata font and available columns.
        free = width - self.columnWidth(0) - self.columnWidth(4)
        unit = QFontMetrics(model.fonts[2]).horizontalAdvance("M")
        artist = model.show_track_credit and free >= 22 * unit + model.cover_size
        album = artist and not model.album_view and free >= 43 * unit + model.cover_size
        for column, visible, share in ((3, album, .28), (2, artist, .24 if album else .34)):
            if self.isColumnHidden(column) == visible:
                self.setColumnHidden(column, not visible)
            if visible:
                wanted = round(free * share)
                if self.columnWidth(column) != wanted:
                    self.horizontalHeader().resizeSection(column, wanted)


def table(model, compact):
    widget = TrackTable()
    widget.setModel(model)
    if model.album_view:
        widget.setColumnHidden(3, True)
    widget.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setShowGrid(False)
    widget.setAlternatingRowColors(True)
    widget.setWordWrap(False)
    widget.setTextElideMode(Qt.TextElideMode.ElideRight)
    widget.setIconSize(QSize(model.cover_size, model.cover_size))
    widget.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    widget.verticalHeader().setVisible(False)
    widget.verticalHeader().setDefaultSectionSize(max(38 if compact else 44, model.cover_size + (8 if compact else 14)))
    header = widget.horizontalHeader()
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    for col in (2, 3):
        header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
    length = max(QFontMetrics(model.fonts[4]).horizontalAdvance("99:59:59"),
                 widget.fontMetrics().horizontalAdvance(model.headerData(4, Qt.Orientation.Horizontal)))
    number = QFontMetrics(model.fonts[0]).horizontalAdvance("99·99" if model.album_view else "99999")
    for col, width in ((0, max(42, number + 20)), (4, max(62, length + 20))):
        header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(col, width)
    return widget
