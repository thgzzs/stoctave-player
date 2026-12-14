"""Explore bookmarks and on-demand ListenBrainz recommendations."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QInputDialog, QListWidget, QListWidgetItem, QWidget

from .discovery_extras import bookmark, created_for, recommendations
from .lookup import choose, fetch
from .matching import local_picks
from .online import LookupError
from .connectivity import open_link
from .ui import ActionGrid, WheelScroll, button, label, stack


class LinksPage(QWidget):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.rows = None
        layout = stack(self, spacing=9)
        hint = label(host.text("Save Bandcamp albums and Mixcloud shows to open in your browser."), "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.listing = QListWidget()
        self.listing.setAccessibleName(host.text("External bookmarks"))
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.listing.setWordWrap(True)
        self.listing.itemActivated.connect(self.open)
        WheelScroll(self.listing, host.motion_enabled)
        layout.addWidget(self.listing, 1)
        layout.addWidget(ActionGrid([button(host.text("From your library"), lambda: show_local(host), style="primary"),
                                      button(host.text("Save link…"), self.add, style="primary"),
                                      button(host.text("Open in browser"), self.open, style="flat"),
                                      button(host.text("Remove link"), self.remove, style="flat"),
                                      button(host.text("ListenBrainz recommendations…"), lambda: show_recommendations(host),
                                             style="flat")]))
        self.refresh_local()

    def refresh_local(self):
        rows = self.host.db.query("SELECT id,provider,title,url FROM external_bookmarks ORDER BY id DESC LIMIT 500")
        if self.rows == rows:
            return
        self.rows = rows
        selected = self.listing.currentItem()
        selected_key = selected.data(Qt.ItemDataRole.UserRole)[0] if selected else None
        self.listing.clear()
        for key, provider, title, url in rows:
            item = QListWidgetItem(f"{title} · {provider}")
            item.setData(Qt.ItemDataRole.UserRole, (key, url))
            item.setToolTip(url)
            self.listing.addItem(item)
        self.listing.setCurrentRow(next((i for i, row in enumerate(rows) if row[0] == selected_key), 0))

    def add(self):
        host = self.host
        value, accepted = QInputDialog.getText(self, host.text("Save external link"), host.text("Bandcamp or Mixcloud URL"))
        if not accepted:
            return
        try:
            provider, url = bookmark(value)
        except LookupError as error:
            host.notify(str(error))
            return
        title, accepted = QInputDialog.getText(self, host.text("Save external link"), host.text("Display name"))
        if accepted and (title := title.strip()[:150]):
            host.db.write("""INSERT INTO external_bookmarks(provider,title,url) VALUES(?,?,?)
                ON CONFLICT(url) DO UPDATE SET title=excluded.title""", (provider, title, url))
            self.refresh_local()

    def open(self, *_):
        if item := self.listing.currentItem():
            try:
                _, url = bookmark(item.data(Qt.ItemDataRole.UserRole)[1])
            except LookupError as error:
                self.host.notify(str(error))
                return
            open_link(self.host, url)

    def remove(self):
        if item := self.listing.currentItem():
            self.host.db.write("DELETE FROM external_bookmarks WHERE id=?", (item.data(Qt.ItemDataRole.UserRole)[0],))
            self.refresh_local()


def show_local(host):
    shelves = fetch(host, "Library", lambda stop: local_picks(host.db), message="Finding music in your library…")
    if shelves is None:
        return
    rows = [(section, key, title, artist) for section, tracks in shelves for key, title, artist in tracks]
    if not rows:
        host.notify("Add local music to see recommendations.")
        return
    selected = choose(host, "From your library", [
        f"{host.text(section)} · {title} · {artist}" for section, _, title, artist in rows])
    if selected is not None:
        section, key, title, artist = rows[selected]
        if section in ("Unplayed albums", "Unfinished albums"):
            if group := host.db.edition_key(key):
                host.navigate("Album", group)
        else:
            host.play_track(key)


def show_recommendations(host):
    account, accepted = QInputDialog.getText(host, host.text("ListenBrainz recommendations"),
                                            host.text("ListenBrainz username for public playlists"))
    if not accepted or not account.strip():
        return
    playlists = fetch(host, "ListenBrainz", lambda stop: created_for(account, stop))
    if playlists is None:
        return
    picked = choose(host, "Choose a recommendation playlist", [title for _, title in playlists])
    if picked is None:
        return
    identity, title = playlists[picked]
    rows = fetch(host, "ListenBrainz", lambda stop: recommendations(identity, host.db, stop))
    if rows is None:
        return
    if not rows:
        host.notify("This recommendation playlist has no tracks to show.")
        return
    dialog = QDialog(host)
    dialog.setWindowTitle(host.text("ListenBrainz recommendations"))
    dialog.resize(610, 415)
    layout = stack(dialog, margins=16, spacing=10)
    heading = label(title, "heading")
    heading.setTextFormat(Qt.TextFormat.PlainText)
    heading.setWordWrap(True)
    layout.addWidget(heading)
    listing = QListWidget()
    listing.setWordWrap(True)
    listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    WheelScroll(listing, host.motion_enabled)
    for song, artist, _, key in rows:
        source = host.text("Review versions" if isinstance(key, tuple) else "Library match" if key else "External link")
        listing.addItem(" · ".join(part for part in (song, artist, source) if part))
    layout.addWidget(listing, 1)

    def selected_key(row):
        key = rows[row][3]
        if not isinstance(key, tuple):
            return key
        versions = [track for k in key if (track := host.db.track(k)) and not track.missing]
        index = choose(host, "Review versions", [
            " · ".join(v for v in (t.title, t.artist, t.album, t.year, t.server_name or host.text("Local file"),
                                   f"{t.duration/1000:.1f} s") if v) for t in versions])
        return versions[index].id if index is not None else None

    def open_selected(*_):
        row = listing.currentRow()
        if row >= 0:
            _, _, recording, key = rows[row]
            if key:
                if selected := selected_key(row):
                    host.play_track(selected)
            else:
                link = f"https://musicbrainz.org/recording/{recording}" if recording else f"https://listenbrainz.org/playlist/{identity}"
                open_link(host, link)

    def queue_selected():
        if (row := listing.currentRow()) >= 0 and (key := selected_key(row)):
            host.enqueue([key])

    open_action = button("", open_selected, style="primary")
    enqueue = button(host.text("Add to queue"), queue_selected, style="flat")

    def selection(row):
        local = row >= 0 and rows[row][3] is not None
        review = local and isinstance(rows[row][3], tuple)
        open_action.setText(host.text("Review versions" if review else "Play library match" if local else "Open in browser"))
        enqueue.setEnabled(local)

    listing.currentRowChanged.connect(selection)
    listing.itemActivated.connect(open_selected)
    listing.setCurrentRow(0)
    layout.addWidget(ActionGrid([open_action, enqueue, button(host.text("Close"), dialog.accept, style="flat")]))
    dialog.exec()


def browse_classical(host):
    from .matching import classical_page

    query, ok = QInputDialog.getText(host, host.text("Classical tags"),
                                     host.text("Composer, work or movement (leave blank to browse)"))
    if not ok:
        return
    cursor = 0
    while cursor is not None:
        page = fetch(host, "Library", lambda stop: classical_page(host.db, query, cursor, stop.is_set),
                     timeout=300, message="Reading classical tags from local files…")
        if not page:
            return
        rows, cursor = page
        if not rows:
            host.notify("No matching embedded classical tags.")
            return
        titles = [text for _, text in rows]
        if cursor is not None:
            titles.append(host.text("More results…"))
        selected = choose(host, "Classical tags", titles)
        if selected is None:
            return
        if selected < len(rows):
            host.navigate("Track", rows[selected][0])
            return
