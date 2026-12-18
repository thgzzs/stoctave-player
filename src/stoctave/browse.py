"""Home shelf preferences and collection sorting."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox,
                               QListWidget, QListWidgetItem)
from .ui import CheckItemDelegate, ChoiceBox, button, stack

SHELVES = ("Continue listening", "Pinned", "Recently played tracks", "Recently added albums", "Radio")
COLLECTIONS = ("Albums", "Artists", "Songs", "Favorites", "Genres", "Folders")


def appearance_defaults(settings):
    views = settings.get("views", {})
    settings.setdefault("artist_banners", views.get("Artists", {}).get("banner", True))
    # Carry forward a previous size when moving to a single appearance setting.
    settings.setdefault("artwork_size", views.get("Artists", {}).get("edge", views.get("Albums", {}).get("edge", 180)))


def home_sections(settings):
    order = settings.get("home_order", [])
    return list(dict.fromkeys([key for key in order if key in SHELVES] + list(SHELVES)))


def customize(host):
    t = host.text
    dialog = QDialog(host)
    dialog.setWindowTitle(t("Customize Home"))
    layout = stack(dialog, margins=16, spacing=12)
    listing = QListWidget()
    listing.setItemDelegate(CheckItemDelegate(listing))
    listing.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
    listing.setAccessibleName(t("Home sections"))
    layout.addWidget(listing)

    def fill(order, hidden=()):
        listing.clear()
        for key in order:
            item = QListWidgetItem(t(key))
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setCheckState(Qt.CheckState.Unchecked if key in hidden else Qt.CheckState.Checked)
            listing.addItem(item)
        listing.setCurrentRow(0)

    def move(delta):
        i = listing.currentRow()
        if 0 <= i + delta < listing.count() and i >= 0:
            listing.insertItem(i + delta, listing.takeItem(i))
            listing.setCurrentRow(i + delta)

    fill(home_sections(host.settings), host.settings.get("hidden_shelves", []))
    actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    actions.accepted.connect(dialog.accept)
    actions.rejected.connect(dialog.reject)
    for title, callback in (("Move up", lambda: move(-1)), ("Move down", lambda: move(1)),
                            ("Reset", lambda: fill(SHELVES))):
        layout.addWidget(button(t(title), callback))
    layout.addWidget(actions)
    if dialog.exec():
        items = [listing.item(i) for i in range(listing.count())]
        host.settings.update(home_order=[i.data(Qt.ItemDataRole.UserRole) for i in items],
                             hidden_shelves=[i.data(Qt.ItemDataRole.UserRole) for i in items
                                             if i.checkState() == Qt.CheckState.Unchecked])
        host.save_state()
        host.render()
        host.page_transition.show(host.motion_enabled())
    dialog.deleteLater()


def sort_control(host, view):
    options = [("title", "Sort by title")]
    if view == "Albums":
        options += [("added", "Sort by date added"), ("popular", "Sort by play count")]
    elif view in ("Artists", "Genres", "Folders"):
        options.append(("count", "Sort by track count"))
    else:
        options += [("artist", "Sort by artist"), ("album", "Sort by album"),
                    ("added", "Sort by date added"), ("played", "Sort by last played"),
                    ("popular", "Sort by play count"), ("duration", "Sort by duration")]
    order = ChoiceBox()
    for key, caption in options:
        order.addItem(host.text(caption), key)
    order.setMinimumContentsLength(14)
    order.setCurrentIndex(max(0, order.findData(host.sort)))
    order.setAccessibleName(host.text("Sort by"))
    order.currentIndexChanged.connect(lambda: host.change_sort(order.currentData()))
    return order
