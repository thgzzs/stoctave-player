"""Session-only searches and asynchronous, local discovery."""
from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QWidget

from .lookup import InlineLookup
from .matching import local_picks
from .ui import ActionGrid, button, label, stack


def suggestions(db, stop):
    shelves = local_picks(db, limit=2)
    if stop.is_set():
        return
    random = db.query("""SELECT min(id),album,coalesce(nullif(album_artist,''),artist) AS credit
        FROM tracks WHERE server_id='' AND missing=0 AND album<>''
        GROUP BY album,credit ORDER BY random() LIMIT 1""")
    if stop.is_set():
        return
    genres = [name for name, _ in db.groups("genre", limit=4, sort="count") if name]
    return random, genres, shelves


class Suggestions(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.host = page.host
        self.flow = stack(self, spacing=8)
        self.lookup = InlineLookup(self)
        self.recent = []

    def refresh(self):
        if not self.host.closing and not self.lookup.pending:
            db = self.host.db
            workers = self.host.discovery_workers
            workers[:] = [pair for pair in workers if pair[0].is_alive()]
            workers.append(self.lookup.start(lambda stop: suggestions(db, stop), self.populate))

    def remember(self, phrase):
        self.recent = [phrase] + [q for q in self.recent if q != phrase][:3]

    def populate(self, data, error):
        host = self.host
        if host.closing:
            return
        host.empty(self.flow)

        def group(title, pairs, action, icon):
            if pairs:
                self.flow.addWidget(label(host.text(title), "section"))
                items = [button(name, lambda checked=False, k=key: action(k), style="nav",
                                picture=icon, color=host.colors()["accent"]) for key, name in pairs]
                if icon in ("albums", "play"):
                    tracks = host.db.track_map([k for k, _ in pairs])
                    for control, (key, title) in zip(items, pairs):
                        if key in tracks:
                            edge = host.ui_size(32)
                            cover = host.art.get(tracks[key].artwork, title, edge, host.devicePixelRatioF())
                            control.setIcon(QIcon(cover))
                            control.setIconSize(QSize(edge, edge))
                self.flow.addWidget(ActionGrid(items, columns=2))

        def recall(query):
            self.page.query.setText(query)
            self.page.query.setFocus()

        def album(key):
            track = host.db.track(key)
            if track and not track.missing:
                host.open_track_album(track)

        group("Recent searches", [(q, q) for q in self.recent], recall, "search")
        if data is None:
            self.flow.addWidget(label(host.text("Could not load suggestions."), "muted"))
            return
        random, genres, shelves = data
        if not any(rows for _, rows in shelves):
            self.flow.addWidget(label(host.text("Add music to discover albums offline."), "muted"))
            self.flow.addWidget(button(host.text("Add music"), host.import_menu, style="primary"))
        else:
            if random:
                key, name, credit = random[0]
                group("Random album", [(key, " · ".join(filter(None, (name, credit))))], album, "albums")
            for title, rows in shelves:
                if title == "Recently added" and any(r for t, r in shelves if t != title):
                    continue
                is_album = title in ("Unfinished albums", "Unplayed albums")
                group(title, [(k, " · ".join(filter(None, (name, credit)))) for k, name, credit in rows],
                      album if is_album else host.play_track, "albums" if is_album else "play")
            group("Genres", [(g, g) for g in genres], lambda g: host.navigate("Group", ("genre", g)), "genre")
        host.radio_shortcuts(self.flow)
