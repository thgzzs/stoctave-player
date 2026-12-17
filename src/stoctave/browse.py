"""Local browsing preferences. Filter text lives only for this session."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFormLayout,
                               QListWidget, QListWidgetItem)
from .ui import CheckItemDelegate, ChoiceBox, CheckBox, SearchEdit, button, stack

SHELVES = ("Continue listening", "Pinned", "Recently played tracks", "Recently added albums", "Radio")
COLLECTIONS = ("Albums", "Artists", "Songs", "Favorites", "Genres", "Folders")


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


def options(host):
    view = host.selection[0]
    if view == "Home":
        return customize(host)
    t = host.text
    dialog = QDialog(host)
    dialog.setWindowTitle(t(view) + " · " + t("View options"))
    form = QFormLayout(dialog)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    query = SearchEdit(host.filters.get(view, ""))
    query.setClearButtonEnabled(True)
    query.setMaxLength(160)
    query.setAccessibleName(t("Filter"))
    form.addRow(t("Filter"), query)
    preferences = dict(host.settings.get("views", {}))
    prefs = dict(preferences.get(view, {}))

    def choice(name, values, current):
        box = ChoiceBox()
        box.setAccessibleName(t(name))
        for key, title in values:
            box.addItem(t(title), key)
        box.setCurrentIndex(max(0, box.findData(current)))
        form.addRow(t(name), box)
        return box

    track_view = view in ("Songs", "Favorites")
    art_view = view in ("Albums", "Artists")
    if not track_view:
        sorts = [("title", "Title"), ("count", "Track count")]
        if view == "Albums":
            sorts = [("title", "Title"), ("added", "Date added"), ("popular", "Play count")]
        sort = choice("Sort by", sorts, prefs.get("sort"))
    if art_view:
        grid = host.album_grid if view == "Albums" else host.settings.get("artist_grid", True)
        mode = choice("Layout", [(True, "Artwork view"), (False, "List view")], grid)
        size = choice("Artwork size", [(132, "Medium"), (104, "Small"), (180, "Large")], prefs.get("edge", 132))
    if track_view:
        mode = choice("Layout", [(False, "Table"), (True, "List view")], prefs.get("list", False))
    if view == "Artists":
        banner = CheckBox(t("Artist banners"))
        banner.setChecked(prefs.get("banner", True))
        form.addRow(banner)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    if dialog.exec():
        host.filters[view] = query.text().strip()
        if not track_view:
            prefs["sort"] = sort.currentData()
        if art_view:
            prefs["edge"] = size.currentData()
            if view == "Albums":
                host.album_grid = host.settings["album_grid"] = mode.currentData()
            else:
                host.settings["artist_grid"] = mode.currentData()
                prefs["banner"] = banner.isChecked()
        if track_view:
            prefs["list"] = mode.currentData()
        preferences[view] = prefs
        host.settings["views"] = preferences
        host.group_page = 0
        host.snapshots.pop(host.selection, None)
        host.list_positions.pop(host.selection, None)
        host.save_state()
        host.render()
        host.page_transition.show(host.motion_enabled())
    dialog.deleteLater()
