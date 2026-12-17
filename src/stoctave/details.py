"""Shared detail controls. Collection favorites never change individual tracks."""
import random

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QWidget

from .lyric_view import LyricsView
from .ui import ActionGrid, PlayerMenu, button, chosen, icon, menu_anchor, stack


def collection_actions(host, title, reader, play, extra=()):
    view, detail = host.selection
    stored = list(detail) if isinstance(detail, tuple) else detail
    t = host.text

    def shuffle():
        ids = reader(0, -1, ids=True)
        random.shuffle(ids)
        host.play_collection(ids, skip_unavailable_head=True)

    def toggle():
        saved = host.db.setting("favorite_collections", [])
        current = [view, stored, title]
        previous = next((item for item in saved if item[:2] == current[:2]), None)
        if previous:
            saved.remove(previous)
        else:
            saved.insert(0, current)
        host.db.configure("favorite_collections", saved)
        reflect(saved)

    def reflect(saved):
        active = any(item[:2] == [view, stored] for item in saved)
        name = t("Remove from favorites" if active else "Add to favorites")
        heart.setAccessibleName(name)
        heart.setToolTip(name)
        heart.setIcon(icon("heart-filled" if active else "heart", host.colors()["accent" if active else "text"]))
        chosen(heart, active)

    def menu():
        actions = PlayerMenu(more)
        actions.addAction(t("Play next"), lambda: host.enqueue(reader(0, -1, ids=True), True))
        actions.addAction(t("Add to queue"), lambda: host.enqueue(reader(0, -1, ids=True)))
        for name, callback in extra:
            actions.addAction(t(name), callback)
        actions.exec(menu_anchor(more))
        actions.deleteLater()

    heart = host.control("Favorite", "heart", toggle)
    reflect(host.db.setting("favorite_collections", []))
    more = host.control("More actions", "more", menu)
    mix = host.control("Shuffle", "shuffle", shuffle)
    mix.setEnabled(play.isEnabled())
    return ActionGrid([play, mix, heart, more, host.pin_control(view, detail, title)], columns=5, compact=True)


def favorite_collections(host, layout):
    entries = host.db.setting("favorite_collections", [])
    if not entries:
        return
    playlists = dict(host.db.query("SELECT id,name FROM playlists"))
    controls = []
    for view, detail, title in entries:
        if view == "Playlist":
            if detail not in playlists:
                continue
            title = playlists[detail]
        key = tuple(detail) if isinstance(detail, list) else detail
        if host.filters.get("Favorites", "").casefold() in title.casefold():
            controls.append(button(title, lambda checked=False, v=view, k=key: host.navigate(v, k),
                                   style="nav", picture="heart-filled", color=host.colors()["accent"]))
    if controls:
        layout.addWidget(ActionGrid(controls, columns=2))


def disclosure(host, layout, title, panel):
    toggle = button(host.text(title), lambda: None, style="nav", picture="plus", color=host.colors()["accent"])
    toggle.setCheckable(True)
    toggle.toggled.connect(panel.setVisible)
    toggle.toggled.connect(lambda expanded: toggle.setIcon(icon("minus" if expanded else "plus", host.colors()["accent"])))
    panel.hide()
    layout.addWidget(toggle)
    layout.addWidget(panel)
    return toggle


def immersive(host, track, lyrics):
    view = QDialog(host)
    view.setWindowTitle(track.title)
    view.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    layout = stack(view, margins=24, spacing=16)
    top = QWidget()
    row = stack(top, horizontal=True, spacing=8)
    row.addWidget(host.detail_identity(track.title, track.credit), 1)
    row.addWidget(host.control("Close", "close", view.close))
    layout.addWidget(top)
    listing = LyricsView(lyrics, host.motion_enabled)
    listing.setAccessibleName(host.text("Lyrics"))
    listing.setStyleSheet(f"QListWidget#trackLyrics {{font-size: {host.ui_size(24)}px;}}")
    layout.addWidget(listing, 1)
    if lyrics[0][0] is not None:
        if not track.missing:
            listing.itemActivated.connect(lambda item: host.seek_track_detail(track, item.data(Qt.ItemDataRole.UserRole)))
        host.immersive = (track.id, listing)
        view.finished.connect(lambda: setattr(host, "immersive", None))
    view.setWindowModality(Qt.WindowModality.WindowModal)
    view.showFullScreen()
    listing.setFocus()
