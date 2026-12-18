"""Size the player in Qt logical pixels. Each pane uses its own available space."""
from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QBoxLayout, QSizePolicy, QStackedWidget, QWidget

from . import browse
from .ui import SPACE, ActionGrid, ElidedLabel, button, chosen, icon, label, stack


def page_inset(width):
    return SPACE * max(4, min(8, round(width * .006)))


class LibraryHeader(QWidget):
    """A fixed sibling of the scrolling page. Collection pages share the same widgets."""
    pages = ("Home", "Albums", "Songs", "Favorites")
    destinations = ("Home", *browse.COLLECTIONS)

    def __init__(self, host):
        super().__init__(host.page)
        self.host = host
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.box = stack(self, spacing=3)
        self.row = QWidget()
        line = stack(self.row, horizontal=True, spacing=8)
        self.title = label("", "heading")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        line.addWidget(self.title, 1)
        self.toggle = host.control("List view", "list", self.toggle_layout)
        self.toggle.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        line.addWidget(self.toggle)
        self.options = host.control("Customize Home", "more", lambda: browse.customize(host))
        line.addWidget(self.options)
        self.box.addWidget(self.row)
        self.description = label("", "muted")
        self.description.setWordWrap(True)
        self.description.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.box.addWidget(self.description)
        self.buttons = []
        for name in self.pages:
            title = host.text("Overview" if name == "Home" else name)
            self.buttons.append(button(title, lambda checked=False, target=name: host.navigate(target), style="tab"))
        self.tabs = ActionGrid(self.buttons, columns=4)
        self.tabs.setObjectName("tabs")
        self.tabs.setMaximumWidth(host.ui_size(520))
        self.box.addWidget(self.tabs)
        self.album_hint = host.text("Browse albums by title")
        self.count_hint = f"999,999,999 {host.text('tracks')}  ·  999,999,999 {host.text('albums')}"
        self.set_page("Home")

    def toggle_layout(self):
        view = self.host.selection[0]
        if view in ("Songs", "Favorites"):
            views = dict(self.host.settings.get("views", {}))
            views[view] = dict(views.get(view, {}), list=not self.host.preference("list", False))
            self.host.settings["views"] = views
            self.host.capture_page()
            self.host.save_state()
            self.host.render()
        elif view == "Artists":
            self.host.toggle_artist_view()
        else:
            self.host.toggle_album_view()

    def set_page(self, page, subtitle=""):
        self.title.setText(self.host.text(page))
        self.options.setVisible(page == "Home")
        self.description.setText(subtitle or self.host.text("Browse your local collection"))
        tracks = page in ("Songs", "Favorites")
        self.toggle.setVisible(tracks or page in ("Albums", "Artists"))
        if tracks:
            name, symbol = ("Table", "grid") if self.host.preference("list") else ("List view", "list")
        elif page in ("Albums", "Artists"):
            grid = self.host.album_grid if page == "Albums" else self.host.settings.get("artist_grid", True)
            name, symbol = ("List view", "list") if grid else ("Artwork view", "grid")
        else:
            name = None
        if name:
            self.toggle.setToolTip(self.host.text(name))
            self.toggle.setAccessibleName(self.host.text(name))
            self.toggle.setIcon(icon(symbol, self.host.colors()["text"]))
        for target, control in zip(self.pages, self.buttons):
            chosen(control, target == page)
        self.fit()

    def fit(self):
        width = self.host.page.width()
        inset = page_inset(width)
        self.box.setContentsMargins(inset, min(inset, 20), inset, 0)
        self.row.setFixedHeight(max(self.title.fontMetrics().height(), self.toggle.height()))
        metrics = self.description.fontMetrics()
        height = max(metrics.boundingRect(0, 0, max(1, width-2*inset), 1000,
                     Qt.TextFlag.TextWordWrap, text).height() for text in (self.album_hint, self.count_hint))
        self.description.setFixedHeight(max(metrics.height(), height))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def changeEvent(self, event):
        super().changeEvent(event)
        if hasattr(self, "count_hint") and event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange,
                                                           QEvent.Type.DevicePixelRatioChange):
            self.fit()


class PageBody(QWidget):
    """Let the viewport determine content width, including after splitter drags."""

    def __init__(self):
        super().__init__()
        self.setObjectName("content")
        self.flow = stack(self)
        self.inset = None
        self.fit(800)

    def fit(self, width):
        inset = page_inset(width)
        if self.inset != inset:
            self.inset = inset
            self.flow.setContentsMargins(inset, min(inset, 20), inset, min(inset, 20))
            self.flow.setSpacing(3 * SPACE if inset < 24 else 4 * SPACE)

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
