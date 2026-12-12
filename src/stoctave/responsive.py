"""Size the player in Qt logical pixels. Each pane uses its own available space."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QBoxLayout, QSizePolicy, QStackedWidget, QWidget

from .ui import ElidedLabel, stack


class PageBody(QWidget):
    """Let the viewport determine content width, including after splitter drags."""

    def __init__(self):
        super().__init__()
        self.setObjectName("content")
        self.flow = stack(self)
        self.inset = None
        self.fit(800)

    def fit(self, width):
        inset = max(10, min(36, round(width * .024)))
        if self.inset != inset:
            self.inset = inset
            self.flow.setContentsMargins(inset, min(inset, 20), inset, min(inset, 20))
            self.flow.setSpacing(max(9, min(16, inset - 3)))

    def resizeEvent(self, event):
        self.fit(event.size().width())
        super().resizeEvent(event)


class AdaptiveRow(QWidget):
    """Stack two groups when the leading group would lose its reading space."""

    def __init__(self, leading, trailing, minimum, *, gap=10):
        super().__init__()
        self.minimum = minimum
        self.trailing = trailing
        self.box = stack(self, horizontal=True, spacing=gap)
        self.box.addWidget(leading, 1)
        self.box.addWidget(trailing)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

    def minimumSizeHint(self):
        return QSize(0, self.box.minimumSize().height())

    def resizeEvent(self, event):
        available = event.size().width() - self.box.spacing()
        required = self.minimum + self.trailing.sizeHint().width()
        direction = (QBoxLayout.Direction.TopToBottom if available < required
                     else QBoxLayout.Direction.LeftToRight)
        if direction != self.box.direction():
            self.box.setDirection(direction)
            self.updateGeometry()
        super().resizeEvent(event)


class PageStack(QStackedWidget):
    """Hidden provider pages should not force the active page to scroll."""

    def __init__(self):
        super().__init__()
        self.currentChanged.connect(self.updateGeometry)

    def minimumSizeHint(self):
        page = self.currentWidget()
        return QSize(0, page.minimumSizeHint().height()) if page else QSize(0, 0)

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page else QSize(0, 0)


class FocusStage(QWidget):
    """Keep the entire cover and title inside the area above the dock."""

    def __init__(self):
        super().__init__()
        self.cover = None
        self.title = ElidedLabel("", "heroTitle")
        self.credit = ElidedLabel("", "muted")
        for line in (self.title, self.credit):
            line.setParent(self)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def display(self, artwork, key, title, credit):
        if self.cover is None:
            self.cover = artwork.widget(key, title, 64, ambient=True)
            self.cover.setParent(self)
        else:
            self.cover.set_cover(key, title)
        self.title.set_full_text(title)
        self.credit.set_full_text(credit)
        self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def fit(self):
        if self.cover is None:
            return
        width, height = self.width(), self.height()
        title_h = self.title.sizeHint().height()
        credit_h = self.credit.sizeHint().height() + 5 if self.credit.full_text else 0
        text_h = title_h + credit_h
        horizontal = height < text_h + 210 or width > height * 2.25
        if horizontal:
            room = min(height, width // 2, 720)
        else:
            room = min(height - text_h - 12, round(width * .86), 800)
        edge = max(0, room // 8 * 8)
        if edge < 64:
            edge = 0
        self.cover.setVisible(bool(edge))
        if edge:
            self.cover.set_square(edge)
        if horizontal and edge:
            length = min(width - edge - 12, max(240, width // 3))
            x = (width - edge - length - 12) // 2
            self.cover.move(x, (height - edge) // 2)
            x += edge + 12
            y = (height - text_h) // 2
            alignment = Qt.AlignmentFlag.AlignLeft
        else:
            length = width
            x = 0
            y = (height - edge - text_h) // 2
            self.cover.move((width - edge) // 2, y)
            y += edge
            alignment = Qt.AlignmentFlag.AlignHCenter
        for line in (self.title, self.credit):
            line.setAlignment(alignment | Qt.AlignmentFlag.AlignVCenter)
        self.title.setGeometry(x, max(0, y), length, title_h)
        self.credit.setVisible(bool(credit_h and height >= text_h))
        self.credit.setGeometry(x, y + title_h + 5, length, max(0, credit_h - 5))
