"""On-demand music server sign-in and browsing."""
from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QSize, Qt, QTimer
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QLineEdit,
                               QListWidget, QListWidgetItem, QWidget)

from . import connectivity
from .library import MusicServer
from .lookup import InlineLookup, fetch
from .navidrome import BROWSE_VIEWS, SERVER_PAGE, Subsonic, UnsupportedBrowse, remote_text, server_url
from .online import LookupError
from .server_credentials import password_for
from .ui import CheckBox, ActionGrid, SearchEdit, ChoiceBox, TrackModel, WheelScroll, button, chosen, label, menu_anchor, stack, table


def sign_in(host, profile=None):
    dialog = QDialog(host)
    dialog.setWindowTitle(host.text("Sign in to music server" if profile else "Connect music server"))
    layout = stack(dialog, margins=16, spacing=9)
    form = QFormLayout()
    name = QLineEdit()
    url = QLineEdit()
    url.setPlaceholderText("https://music.example.org")
    user = QLineEdit()
    secret = QLineEdit()
    secret.setEchoMode(QLineEdit.EchoMode.Password)
    if profile is None:
        form.addRow(host.text("Server name"), name)
        form.addRow(host.text("Server address"), url)
        form.addRow(host.text("Username"), user)
    else:
        identity = label(f"{profile.name} · {profile.username}", "muted")
        identity.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(identity)
    form.addRow(host.text("Password"), secret)
    layout.addLayout(form)
    hint = label(host.text("For Koel, use your email and the generated key from Profile → Subsonic. Ampache uses its Subsonic password."), "muted")
    hint.setWordWrap(True)
    layout.addWidget(hint)
    remember = CheckBox(host.text("Remember in system credential store"))
    layout.addWidget(remember)
    status = label("", "muted")
    status.setWordWrap(True)
    layout.addWidget(status)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)

    def submit():
        nonlocal client
        if not secret.text():
            status.setText(host.text("Enter the server password."))
            return
        target = profile
        if target is None:
            try:
                address = server_url(url.text())
            except LookupError as error:
                status.setText(host.text(str(error)))
                return
            if not name.text().strip() or not user.text().strip():
                status.setText(host.text("Enter a name and username for this server."))
                return
            target = MusicServer(uuid4().hex, name.text().strip(), address, user.text().strip())
        candidate = Subsonic(target, secret.text())
        dialog.setEnabled(False)
        try:
            connection = fetch(host, "Music server", lambda stop: candidate.probe(stop, extensions=True))
        finally:
            dialog.setEnabled(True)
        if connection is not None:
            client = candidate
            dialog.accept()
        else:
            status.setText(host.text("Could not connect. Check the server address and sign-in, then retry."))

    for entry in (name, url, user, secret):
        entry.setMaxLength(1024)
    buttons.accepted.connect(submit)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    client = None
    if dialog.exec() != QDialog.DialogCode.Accepted or client is None:
        return None
    secret.clear()
    password = client.password
    profile = host.db.save_music_server(client.profile)
    client.profile = profile
    host.server_clients[profile] = client
    host.server_passwords[profile] = password
    if remember.isChecked():
        saved = fetch(host, "Music server", lambda _stop: password_for(profile, password) is True)
        if saved is False:
            host.notify(host.text("The password is available for this session. The system store was unavailable."))
    return client


def connection_for(host, profile, password):
    client = host.server_clients.get(profile)
    if client is None or client.password != password:
        client = host.server_clients[profile] = Subsonic(profile, password)
    return client


def server_session(host, profile):
    password = host.server_passwords.get(profile)
    if password is None:
        password = fetch(host, "Music server", lambda _stop: password_for(profile))
    if password:
        host.server_passwords[profile] = password
        return connection_for(host, profile, password)
    return sign_in(host, profile)


class ServerBrowser(QDialog):
    def __init__(self, host, client, album_id, *, discovery=False, embedded=False, search_only=False):
        super().__init__(host, Qt.WindowType.Widget if embedded else Qt.WindowType.Dialog)
        self.host, self.client = host, client
        self.discovery = discovery
        self.embedded = embedded
        if embedded:
            self.setObjectName("embeddedServerBrowser")
            self.setStyleSheet("QDialog#embeddedServerBrowser { background: transparent; }")
        self.inline = InlineLookup(self) if embedded else None
        self.listing = self.model = None
        self.setWindowTitle(host.text("Discover on Audius" if discovery else "Music servers"))
        self.resize(750, 540)
        bounds = host.screen().availableGeometry()
        self.resize(min(self.width(), bounds.width() - 24), min(self.height(), bounds.height() - 64))
        layout = stack(self, margins=0 if embedded else 16, spacing=8)
        source = label(client.profile.name, "section")
        source.setTextFormat(Qt.TextFormat.PlainText)
        source.setWordWrap(True)
        source.setToolTip(client.profile.url)
        layout.addWidget(source)
        discovery_page = embedded and (discovery or search_only)
        source.setHidden(discovery_page)
        tabs = []
        self.tabs = {}
        self.album_views = None
        if not discovery and not search_only:
            views = self.album_views = ChoiceBox()
            views.setAccessibleName(host.text("Browse server albums"))
            for page in BROWSE_VIEWS:
                views.addItem(host.text(page), page)
            views.activated.connect(lambda index: self.change_page(views.itemData(index)))
            tabs.append(views)
        for name in (() if discovery or search_only else ("Artists", "Search")):
            control = button(host.text(name), lambda _checked=False, page=name: self.change_page(page), style="nav")
            tabs.append(control)
            self.tabs[name] = control
        if tabs:
            tabs.append(button(host.text("Sign in…"), self.sign_in_again, style="flat"))
            layout.addWidget(ActionGrid(tabs, columns=4, compact=True))
        self.search_row = QWidget()
        query_tools = stack(self.search_row, horizontal=True, spacing=6)
        self.query = SearchEdit()
        self.query.setPlaceholderText(host.text("Title or artist"))
        self.query.setAccessibleName(host.text("Search this source"))
        self.query.setClearButtonEnabled(True)
        self.query.textChanged.connect(self.clear_search)
        self.query.setMaxLength(250)
        self.query.returnPressed.connect(self.submit_search)
        self.search_button = button(host.text("Search"), self.submit_search, style="primary")
        self.search_button.setAutoDefault(False)
        query_tools.addWidget(self.query, 1)
        query_tools.addWidget(self.search_button)
        layout.addWidget(self.search_row)
        self.heading = label("", "caption")
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)
        self.heading.setHidden(discovery_page)
        self.results_widget = body = QWidget()
        self.results = stack(body, spacing=5)
        layout.addWidget(body, 1)
        self.status = label("", "muted")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        footer = []
        self.back = button(host.text("Back"), self.go_back, style="flat")
        self.previous = button(host.text("Previous page"), lambda: self.step(-1), style="flat")
        self.forward = button(host.text("Next page"), lambda: self.step(1), style="flat")
        if not (discovery or search_only):
            footer.append(self.back)
        footer.extend((self.previous, self.forward))
        self.retry = retry = button(host.text("Retry"), self.refresh, style="flat")
        close = button(host.text("Close"), self.accept, style="flat")
        for control in (self.back, self.previous, self.forward, retry, close, *self.tabs.values()):
            control.setAutoDefault(False)
        footer.append(retry)
        if embedded:
            self.cancel_search = button(host.text("Cancel"), self.cancel_request, style="flat")
            self.cancel_search.hide()
            footer.append(self.cancel_search)
        else:
            footer.append(close)
        self.footer = ActionGrid(footer, columns=len(footer), compact=True)
        layout.addWidget(self.footer)
        retry.hide()
        self.previous.hide()
        self.forward.hide()
        self.suggestions = None
        if discovery_page:
            self.footer.hide()
            self.results_widget.hide()
            from .suggestions import Suggestions
            self.suggestions = Suggestions(self)
            layout.addWidget(self.suggestions)
        self.history = []
        self.loading = False
        self.page = (("Album", {"id": album_id}, "", 0) if album_id
                     else ("Search" if discovery or search_only else "Albums", {}, "", 0))
        # A submitted search takes precedence over the deferred initial render.
        first_page = self.page
        QTimer.singleShot(0, self, lambda: self.refresh() if self.page is first_page else None)

    def text(self, message):
        return self.host.text(message)

    def notify(self, message):
        self.status.setText(self.text(message))
        # Modal fetch reports the error here and returns None on cancellation too.
        if not self.inline and self.loading:
            self.retry.setVisible(connectivity.retryable(message))

    def clear_search(self, text):
        if not text and self.suggestions and self.page[2]:
            self.cancel_request()
            self.page = "Search", {}, "", 0
            self.refresh()

    def submit_search(self):
        if self.inline and self.loading:
            self.cancel_request()
        phrase = self.query.text().strip()
        if phrase:
            if self.suggestions:
                self.suggestions.remember(phrase)
            self.change_page("Search", search=phrase)
        else:
            self.notify("Enter a track title or artist. Try “chill” on Audius." if self.discovery
                        else "Enter a title, artist or album to search.")
            self.query.setFocus()

    def change_page(self, page, item=None, search=""):
        if self.loading:
            if not self.inline:
                return
            self.cancel_request()
        if page == "Search" and not search and self.page[0] == "Search":
            self.query.setFocus()
            return
        if page != "Search" or self.page[0] != "Search":
            self.history.append(self.page)
        if page == "Search" and not search and self.page[0] != "Search":
            search = self.query.text().strip()
        self.page = page, item or {}, search, 0
        self.refresh()

    def go_back(self):
        if self.history:
            self.page = self.history.pop()
            self.refresh()

    def step(self, delta):
        page, item, search, offset = self.page
        self.page = page, item, search, max(0, offset + delta * SERVER_PAGE)
        self.refresh()

    def sign_in_again(self):
        if client := sign_in(self.host, self.client.profile):
            self.client = client
            self.refresh()

    def cancel_request(self):
        if self.inline:
            self.inline.cancel()
            self.cancel_search.hide()
        if self.loading:
            self.show_suggestions()
        self.loading = False
        self.notify("")

    def refresh(self):
        if self.loading:
            return
        self.notify("")
        self.host.empty(self.results)
        self.listing = self.model = None
        page, item, search, offset = self.page
        if self.album_views:
            self.album_views.setCurrentIndex(self.album_views.findData("Genres" if page == "Genre" else page))
            self.album_views.setPlaceholderText(self.text("Browse albums"))
            for index in range(self.album_views.count()):
                self.album_views.model().item(index).setEnabled(
                    self.album_views.itemData(index) not in self.client.unavailable_views)
        for name, tab in self.tabs.items():
            chosen(tab, page == name)
        self.search_row.setVisible(page == "Search")
        self.heading.setText(search if self.discovery and search else remote_text(item, "name") or self.text(page))
        self.back.setEnabled(bool(self.history))
        self.retry.hide()
        self.previous.setVisible(offset > 0)
        self.forward.hide()
        self.previous.setEnabled(offset > 0)
        if self.suggestions:
            self.suggestions.hide()
        if search:
            self.query.setText(search)
        self.forward.setEnabled(False)
        if page == "Search" and not search:
            self.query.setFocus()
            if self.suggestions:
                self.show_suggestions()
                if connectivity.offline.is_set():
                    self.notify(connectivity.OFFLINE)
                return
            self.notify("Enter a track title or artist. Try “chill” on Audius." if self.discovery
                        else "Enter a title, artist or album to search.")
            return
        if self.inline and connectivity.offline.is_set():
            self.show_results(None, connectivity.OFFLINE)
            return
        self.footer.show()
        self.loading = True
        provider = "Audius" if self.discovery else "Music server"

        def request(stop):
            try:
                return self.client.browse(stop, page, offset, key=remote_text(item, "id"), query=search)
            except UnsupportedBrowse:
                return None if stop.is_set() else False

        if self.inline:
            self.cancel_search.show()
            self.notify(self.text("Looking up on {provider}…").format(provider=self.text(provider)))
            self.inline.start(request, self.show_results)
        else:
            self.show_results(fetch(self, provider, request))

    def show_suggestions(self):
        if self.suggestions:
            self.results_widget.hide()
            self.footer.setVisible(not self.retry.isHidden() or not self.previous.isHidden() or not self.forward.isHidden())
            self.suggestions.show()
            self.suggestions.refresh()

    def show_results(self, items, error=""):
        self.loading = False
        if self.inline:
            self.cancel_search.hide()
            self.notify(error)
        if items is None:
            if self.inline:
                self.retry.setVisible(connectivity.retryable(error))
            self.show_suggestions()
            return
        page, item, _, _ = self.page
        if items is False:
            if self.album_views:
                for index in range(self.album_views.count()):
                    if self.album_views.itemData(index) in self.client.unavailable_views:
                        self.album_views.model().item(index).setEnabled(False)
            self.notify("This view is unavailable on this music server. Choose another view or sign in again to retry.")
            return
        self.results_widget.show()
        if self.suggestions:
            self.footer.setVisible(self.page[3] > 0 or len(items) > SERVER_PAGE)
        self.forward.setVisible(len(items) > SERVER_PAGE)
        self.forward.setEnabled(len(items) > SERVER_PAGE)
        hidden_matches = any(item is None for item in items[:SERVER_PAGE])
        items = [item for item in items[:SERVER_PAGE] if item is not None]
        if not items:
            self.show_suggestions()
            if self.discovery:
                self.notify("These Audius matches are unavailable for public playback." if hidden_matches
                            else "No tracks matched on Audius. Try a different title or artist.")
            else:
                self.notify("No results on this music server.")
        elif page in ("Album", "Search"):
            self.show_tracks(items, item)
        else:
            self.show_groups(items, {"Artists": "Artist", "Genres": "Genre"}.get(page, "Album"))

    def show_groups(self, results, category):
        listing = QListWidget()
        listing.setWordWrap(True)
        listing.setTextElideMode(Qt.TextElideMode.ElideRight)
        for data in results:
            entry = QListWidgetItem(" · ".join(filter(None, (remote_text(data, "name"), remote_text(data, "artist")))))
            entry.setData(Qt.ItemDataRole.UserRole, data)
            listing.addItem(entry)
        listing.setCurrentRow(0)
        listing.itemActivated.connect(lambda entry: self.change_page(category, entry.data(Qt.ItemDataRole.UserRole)))
        self.results.addWidget(listing, 1)
        WheelScroll(listing, self.host.motion_enabled)
        self.results.addWidget(button(self.text("Open selected"), lambda: listing.itemActivated.emit(listing.currentItem())
                                      if listing.currentItem() is not None else None))

    def show_tracks(self, items, album):
        profile = self.client.profile
        tracks = self.tracks = self.host.db.server_tracks(profile, items, album)
        model = TrackModel(lambda offset, limit, count=False: len(self.tracks) if count else self.tracks[offset:offset + limit],
                           self.host.art, self.host.colors(), active=self.host.queue.current, translate=self.text,
                           album_view=self.page[0] == "Album", text_scale=self.host.settings.get("scale", 100))
        listing = self.listing = table(model, self.host.settings.get("density") == "Compact")
        self.model = model
        self.track_keys = [track.id for track in tracks]
        model.setParent(listing)
        listing.activated.connect(lambda index: self.host.play_track(tracks[index.row()].id))
        listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        listing.customContextMenuRequested.connect(lambda point: self.host.track_menu(listing, model, point))
        WheelScroll(listing, self.host.motion_enabled)
        self.results.addWidget(listing, 1)
        def selection(action):
            keys = [tracks[index.row()].id for index in sorted(listing.selectionModel().selectedRows(),
                                                               key=lambda index: index.row())]
            if keys:
                action(keys)
                model.set_active(self.host.queue.current)

        actions = [
            ("Play", lambda: selection(lambda keys: self.host.play_track(keys[0]))),
            ("Play next", lambda: selection(lambda keys: self.host.enqueue(keys, True))),
            ("Add to queue", lambda: selection(self.host.enqueue)),
            ("Track details", lambda: selection(self.open_details)),
            ("Favorite", lambda: selection(lambda keys: self.host.toggle_favorite(keys[0]))),
        ]
        if self.page[0] == "Album" and tracks[0].remote_cover:
            actions.append(("Load cover", lambda: self.fetch_cover(tracks[0].remote_cover, items, album)))
        controls = [button(self.text(title), action, style="flat") for title, action in actions]
        more = button(self.text("More actions"), lambda: self.open_actions(listing, model, more), style="flat")
        controls.append(more)
        for control in controls:
            control.setAutoDefault(False)
        self.results.addWidget(ActionGrid(controls))
        listing.selectRow(0)

    def open_actions(self, listing, model, control):
        if listing.currentIndex().isValid():
            self.host.track_menu(listing, model, anchor=menu_anchor(control))

    def refresh_local(self):
        if self.suggestions and not self.suggestions.isHidden():
            self.suggestions.refresh()
        if self.model:
            lookup = self.host.db.track_map(self.track_keys)
            self.tracks = [lookup[key] for key in self.track_keys]
            self.model.pages.clear()
            self.listing.viewport().update()

    def open_details(self, keys):
        if not self.embedded:
            self.accept()
        self.host.navigate("Track", keys[0])

    def fetch_cover(self, cover_id, items, album):
        host = self.host
        profile = self.client.profile
        if host.db.set_server_cover(profile.id, cover_id):
            host.empty(self.results)
            self.show_tracks(items, album)
            return
        data = fetch(self, "Music server", lambda stop: self.client.request(
            "getCoverArt", stop, cover=True, id=cover_id, size=256))
        if data is None:
            return
        source = QBuffer()
        source.setData(QByteArray(data))
        source.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(source)
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > 4_000_000:
            self.notify("The music server returned an invalid cover.")
            return
        reader.setScaledSize(size.scaled(QSize(256, 256), Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        target = QBuffer()
        target.open(QIODevice.OpenModeFlag.WriteOnly)
        if image.isNull() or not image.save(target, "PNG"):
            self.notify("The music server returned an invalid cover.")
            return
        art = host.db.store_artwork(bytes(target.data()))
        host.db.set_server_cover(profile.id, cover_id, art)
        host.reload_current()
        host.empty(self.results)
        self.show_tracks(items, album)
