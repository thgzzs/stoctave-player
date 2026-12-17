"""Browse online sources in the main player pane."""
from __future__ import annotations

from dataclasses import replace
import sqlite3

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QFormLayout, QFrame, QLineEdit, QScrollArea, QWidget

from . import connectivity
from .audius import Audius, PROFILE
from .lookup import InlineLookup
from .navidrome import BITRATES, bitrate_for
from .online import online_client
from .radio import ask_station, catalog_station, radio_bookmarks, stream_candidates
from .server_browser import ServerBrowser, server_session, sign_in
from .responsive import PageBody, PageStack
from .ui import ActionGrid, SearchEdit, ChoiceBox, TrackModel, WheelScroll, button, chosen, label, menu_anchor, stack, table


class ExplorePage(QScrollArea):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.pages = {}
        self.tabs = {}
        self.sources = {}
        self.source_id = PROFILE.id
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        WheelScroll(self, host.motion_enabled)
        body = PageBody()
        self.setWidget(body)
        layout = body.flow
        host.heading(layout, "Discover", subtitle="")
        for name in ("Discover", "Radio", "Music servers", "Links"):
            self.tabs[name] = button(host.text("Search" if name == "Discover" else name),
                                     lambda _checked=False, name=name: self.switch(name), style="tab")
        tabs = QFrame()
        tabs.setObjectName("tabs")
        tabs.setMaximumWidth(host.ui_size(485))
        stack(tabs, margins=3).addWidget(ActionGrid(list(self.tabs.values()), columns=len(self.tabs)))
        layout.addWidget(tabs)
        self.deck = PageStack()
        self.deck.setObjectName("exploreDeck")
        panel = QFrame()
        panel.setObjectName("glassPanel")
        inside = stack(panel, margins=12, spacing=9)
        self.source_row = QWidget()
        source_tools = stack(self.source_row, horizontal=True, spacing=8)
        source_tools.addWidget(label(host.text("Search source"), "muted"))
        self.source_picker = ChoiceBox()
        self.source_picker.setAccessibleName(host.text("Search source"))
        self.source_picker.setMaximumWidth(host.ui_size(285))
        self.source_picker.currentIndexChanged.connect(self.pick_source)
        source_tools.addWidget(self.source_picker, 1)
        source_tools.addStretch(1)
        inside.addWidget(self.source_row)
        inside.addWidget(self.deck, 1)
        layout.addWidget(panel, 1)
        self.switch("Discover")

    def switch(self, name):
        if name != "Discover" and "Discover" in self.pages and self.deck.currentWidget() is self.pages["Discover"]:
            self.pages["Discover"].cancel_request()
        if name not in self.pages:
            if name == "Discover":
                self.host.db.save_music_server(PROFILE)
                page = ServerBrowser(self.host, Audius(online_client(self.host)), "", discovery=True, embedded=True)
                self.sources[PROFILE.id] = page
            elif name == "Radio":
                page = RadioPage(self.host)
            elif name == "Music servers":
                page = ServersPage(self.host)
            else:
                from .discovery_extras_ui import LinksPage

                page = LinksPage(self.host)
            self.pages[name] = page
            self.deck.addWidget(page)
        for other, control in self.tabs.items():
            chosen(control, other == name)
        self.deck.setCurrentWidget(self.pages[name])
        self.source_row.setVisible(name == "Discover")
        if name == "Discover":
            self.refresh_sources()
        self.refresh_local()

    def refresh_sources(self):
        profiles = self.host.db.music_servers()
        if self.source_id != PROFILE.id and not any(profile.id == self.source_id for profile in profiles):
            self.sources[self.source_id].cancel_request()
            self.source_id = PROFILE.id
            self.pages["Discover"] = self.sources[PROFILE.id]
            self.deck.setCurrentWidget(self.pages["Discover"])
        with QSignalBlocker(self.source_picker):
            self.source_picker.clear()
            self.source_picker.addItem(PROFILE.name, PROFILE.id)
            for profile in profiles:
                self.source_picker.addItem(profile.name, profile.id)
            self.source_picker.setCurrentIndex(max(0, self.source_picker.findData(self.source_id)))

    def pick_source(self, _index):
        key = self.source_picker.currentData()
        previous = self.sources[self.source_id]
        if not key or key == self.source_id:
            return
        page = self.sources.get(key)
        if page is None:
            profile = next((profile for profile in self.host.db.music_servers() if profile.id == key), None)
            client = server_session(self.host, profile) if profile else None
            if client is None:
                self.refresh_sources()
                return
            page = ServerBrowser(self.host, client, "", embedded=True, search_only=True)
            self.sources[key] = page
            self.deck.addWidget(page)
        previous.cancel_request()
        self.source_id = key
        self.pages["Discover"] = page
        self.deck.setCurrentWidget(page)
        page.refresh_local()

    def refresh_local(self):
        current = self.deck.currentWidget()
        if current is not None:
            current.refresh_local()

    def search_online(self, query):
        self.switch("Discover")
        page = self.pages["Discover"]
        page.query.setText(query)
        page.submit_search()

    def open_server(self, *, connect=False, server_id="", album_id=""):
        self.switch("Music servers")
        page = self.pages["Music servers"]
        if connect:
            page.connect_server()
        elif server_id:
            page.open_profile(server_id, album_id)


class RadioPage(QWidget):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.client = online_client(host)
        self.lookup = InlineLookup(self)
        self.saved_selection = None
        self.keys = None  # None displays the stations saved in this profile.
        self.tracks = []
        self.layout = stack(self, spacing=8)
        self.search = SearchEdit()
        self.search.setPlaceholderText(host.text("Search station name"))
        self.search.setAccessibleName(host.text("Station name"))
        self.search.setMaxLength(100)
        self.search.returnPressed.connect(self.search_stations)
        search_row = QWidget()
        line = stack(search_row, horizontal=True, spacing=6)
        line.addWidget(self.search, 1)
        line.addWidget(button(host.text("Find stations"), self.search_stations, style="primary"))
        self.layout.addWidget(search_row)
        filters = QFrame()
        form = QFormLayout(filters)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.filters = {}
        for key, title in (("country", "Country"), ("language", "Language"), ("tag", "Genre")):
            entry = QLineEdit()
            entry.setMaxLength(80)
            entry.returnPressed.connect(self.search_stations)
            form.addRow(host.text(title), entry)
            self.filters[key] = entry
        filters.hide()
        self.layout.addWidget(filters)
        self.tools((
            ("Station filters", lambda: filters.setVisible(not filters.isVisible())),
            ("Saved stations", self.saved),
            ("Open radio link…", self.open_stream),
            ("Radio bookmarks…", lambda: radio_bookmarks(host)),
            ("Station library…", self.station_library),
        ))
        self.status = label("", "muted")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.layout.addWidget(self.status)
        results = QWidget()
        self.results = stack(results, spacing=3)
        results.setMinimumHeight(host.ui_size(116))
        self.layout.addWidget(results, 1)
        self.cancel = button(host.text("Cancel"), self.cancel_search, style="flat")
        self.cancel.hide()
        self.layout.addWidget(self.cancel)
        self.retry = button(host.text("Retry"), self.retry_search, style="flat")
        self.retry.hide()
        self.layout.addWidget(self.retry)
        self.more_control = self.tools((
            ("Play", lambda: self.selected(lambda tracks: host.play_track(tracks[0].id))),
            ("Check connection", lambda: self.selected(lambda tracks: self.check_station(tracks[0]))),
            ("Favorite", lambda: self.selected(lambda tracks: host.toggle_favorite(tracks[0].id))),
            ("Rate track", lambda: self.selected(lambda tracks: host.rate_track(tracks[0]))),
            ("More actions", self.more),
        ))[-1]
        self.listing = self.model = None
        self.refresh_local()

    def tools(self, entries):
        controls = [button(self.host.text(name), action, style="flat") for name, action in entries]
        self.layout.addWidget(ActionGrid(controls, columns=len(controls)))
        return controls

    def retry_search(self):
        self.search.setText(self.last_query["name"])
        for name, entry in self.filters.items():
            entry.setText(self.last_query[name])
        self.search_stations()

    def search_stations(self):
        self.cancel_search()
        criteria = {name: entry.text().strip() for name, entry in self.filters.items()}
        criteria["name"] = self.search.text().strip()
        if not any(criteria.values()):
            self.status.setText(self.host.text("Enter a station name or filter."))
            return
        self.last_query = criteria
        if connectivity.offline.is_set():
            self.status.setText(self.host.text(connectivity.OFFLINE))
            return
        self.status.setText(self.host.text("Finding radio stations…"))
        self.cancel.show()

        def finished(results, error):
            self.cancel.hide()
            if results is None:
                self.retry.setVisible(connectivity.retryable(error))
                self.status.setText(self.host.text(error))
                return
            if self.keys is None and self.listing and self.listing.currentIndex().isValid():
                self.saved_selection = self.tracks[self.listing.currentIndex().row()].id
            self.keys = results
            self.status.setText(self.host.text("Search results" if self.keys else "No stations matched. Try a different name."))
            self.refresh_local()

        def request(stop):
            hits = self.client.stations(criteria, stop)
            return [key for hit in hits if not stop.is_set() and (key := catalog_station(self.host.db, hit))]

        self.lookup.start(request, finished)

    def check_station(self, track):
        self.cancel_search()
        self.status.setText(self.host.text("Checking the station address…"))
        self.cancel.show()

        def finished(result, error):
            self.cancel.hide()
            self.status.setText(self.host.text(error or "The station responded. Select Play to test its audio."))

        self.lookup.start(lambda _stop: stream_candidates(track.path, probe_only=True), finished)

    def cancel_search(self):
        self.retry.hide()
        self.lookup.cancel()
        self.cancel.hide()
        self.status.clear()

    def saved(self):
        self.cancel_search()
        returning = self.keys is not None
        self.keys = None
        self.refresh_local()
        if returning and self.listing and self.saved_selection:
            self.listing.selectRow(next((i for i, item in enumerate(self.tracks)
                                         if item.id == self.saved_selection), 0))

    def open_stream(self):
        key = ask_station(self.host, saved=True)
        if key is not None:
            self.host.play_track(key)
            self.saved()

    def station_library(self):
        from .ui import PlayerMenu

        host = self.host
        menu = PlayerMenu(self)

        def edit(tracks):
            host.edit_station_address(tracks[0])

        if self.keys is None and self.listing:
            for caption, step in (("Move up", -1), ("Move down", 1)):
                menu.addAction(host.text(caption), lambda checked=False, delta=step:
                               self.move_station(self.listing.currentIndex().row(), delta))

        def remove(tracks):
            for track in tracks:
                host.db.write("UPDATE radio_stations SET saved=0,favorite=0 WHERE id=?", (-track.id,))
            self.saved()

        menu.addAction(host.text("Import station list…"), self.import_station_list)
        menu.addAction(host.text("Export saved stations…"), self.export_station_list)
        for name, action in (("Edit station…", edit), ("Remove from saved stations", remove)):
            item = menu.addAction(host.text(name), lambda _checked=False, call=action: self.selected(call))
            item.setEnabled(self.listing is not None)
        from PySide6.QtGui import QCursor

        menu.exec(QCursor.pos())

    def import_station_list(self):
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from .station_list import import_stations, read_stations

        host = self.host
        path, _ = QFileDialog.getOpenFileName(self, host.text("Import station list"), "",
                                              host.text("Stoctave station list (*.stations.json)"))
        if not path:
            return

        def preview(rows):
            if not rows:
                host.notify("This station list is empty.")
                return
            sample = "\n".join(row["title"] for row in rows[:12])
            message = host.text("Add {count} station(s) to the saved library? Existing stations will be kept.").format(count=len(rows))
            if QMessageBox.question(self, host.text("Import station list"), f"{message}\n\n{sample}") != QMessageBox.StandardButton.Yes:
                return

            def finish(count):
                if count is not None:
                    self.saved()
                    host.notify(host.text("Saved {count} station(s).").format(count=count))

            host.run_library_job(lambda stop, _: import_stations(host.db, rows, stop), "Importing stations…", finish)

        host.run_library_job(lambda _stop, _report: read_stations(path), "Checking station list…", preview)

    def export_station_list(self):
        from PySide6.QtWidgets import QFileDialog
        from .station_list import export_stations

        host = self.host
        path, _ = QFileDialog.getSaveFileName(self, host.text("Export saved stations"), "radio.stations.json",
                                              host.text("Stoctave station list (*.stations.json)"))
        if not path:
            return
        if not path.casefold().endswith(".stations.json"):
            path += ".stations.json"

        def finish(result):
            if result is not None:
                saved, skipped = result
                host.notify(host.text("Exported {count} station(s). Omitted {skipped} without shareable addresses.").format(
                    count=saved, skipped=skipped))

        host.run_library_job(lambda stop, _: export_stations(host.db, path, stop), "Exporting stations…", finish)

    def move_station(self, row, delta):
        if self.keys is not None or not (0 <= row < len(self.tracks) and 0 <= row+delta < len(self.tracks)):
            return
        if not delta:
            return
        track, target = self.tracks[row], self.tracks[row + delta]
        try:
            moved = self.host.db.move_station(track.id, target.id)
        except sqlite3.Error:
            self.host.notify(self.host.text("Could not save station order."))
            return
        if not moved:
            self.refresh_local()
            return
        changed = track.favorite != target.favorite
        if changed:
            track = replace(track, favorite=target.favorite)
        bar = self.listing.verticalScrollBar()
        offset = bar.value()
        self.model.move_station(self.tracks, row, row + delta, track)
        bar.setValue(offset)
        self.listing.setFocus()
        if self.listing.currentIndex().row() == row + delta:
            self.listing.scrollTo(self.listing.currentIndex())
        if changed and self.host.current and self.host.current.id == track.id:
            self.host.reload_current()

    def refresh_local(self):
        if self.keys is None:
            tracks = self.host.db.stations()
        else:
            lookup = self.host.db.track_map(self.keys)
            tracks = [lookup[key] for key in self.keys if key in lookup]
        if self.listing and tracks == self.tracks and bool(self.listing.reorder_station) == (self.keys is None):
            self.model.set_active(self.host.queue.current)
            return
        key = None
        if self.listing and (old := self.model.track_at(self.listing.currentIndex().row())):
            key = old.id
        self.host.empty(self.results)
        self.tracks = tracks
        self.listing = self.model = None
        if not tracks:
            hint = label(self.host.text("Saved stations appear here. Try a search or open a direct stream URL."), "muted")
            hint.setWordWrap(True)
            self.results.addWidget(hint)
            self.results.addStretch(1)
            return
        self.model = TrackModel(lambda offset, limit, count=False: len(tracks) if count else tracks[offset:offset + limit],
                                self.host.art, self.host.colors(), active=self.host.queue.current, translate=self.host.text,
                                show_track_credit=False, text_scale=self.host.settings.get("scale", 100))
        self.listing = table(self.model, self.host.settings.get("density") == "Compact")
        self.model.setParent(self.listing)
        if self.keys is None:
            self.listing.reorder_station = self.move_station
            self.listing.setAcceptDrops(True)
            self.listing.setToolTip(self.host.text("Drag or press Alt+Up/Down to reorder saved stations."))
        self.listing.setColumnHidden(2, True)
        self.listing.setColumnHidden(3, True)
        self.listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.listing.customContextMenuRequested.connect(lambda point: self.host.track_menu(self.listing, self.model, point))
        self.listing.activated.connect(lambda index: self.host.play_track(tracks[index.row()].id))
        self.results.addWidget(self.listing)
        WheelScroll(self.listing, self.host.motion_enabled)
        self.listing.selectRow(next((i for i, track in enumerate(tracks) if track.id == key), 0))

    def selected(self, action):
        if self.listing:
            chosen_rows = sorted(index.row() for index in self.listing.selectionModel().selectedRows())
            if chosen_rows:
                action([self.tracks[row] for row in chosen_rows])

    def more(self):
        if self.listing and self.listing.currentIndex().isValid():
            self.host.track_menu(self.listing, self.model, anchor=menu_anchor(self.more_control))


class ServersPage(QWidget):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.browser = None
        self.layout = stack(self, spacing=8)
        self.select = ChoiceBox()
        self.select.setAccessibleName(host.text("Music server"))
        self.quality = ChoiceBox()
        self.quality.setAccessibleName(host.text("Server streaming quality"))
        self.quality.setToolTip(host.text("Applies on the next stream. The server may ignore this request."))
        for kbps in BITRATES:
            self.quality.addItem(f"MP3 · {kbps} kbps" if kbps else host.text("Original"), kbps)
        self.quality.activated.connect(self.change_quality)
        self.select.currentIndexChanged.connect(self.show_quality)
        self.layout.addWidget(ActionGrid([self.select, self.quality], columns=2))
        self.browse = button(host.text("Browse server"), lambda: self.open_profile(self.select.currentData()), style="primary")
        connect = button(host.text("Connect music server…"), self.connect_server, style="flat")
        self.playlists = button(host.text("Import server playlist…"), self.import_playlist, style="flat")
        sync = button(host.text("Listening history sync…"), lambda: host.configure_listenbrainz(self), style="flat")
        self.layout.addWidget(ActionGrid([self.browse, connect, self.playlists, sync], columns=4))
        self.body = QWidget()
        self.contents = stack(self.body, spacing=5)
        self.layout.addWidget(self.body, 1)
        hint = label(host.text("Browse your own library on an OpenSubsonic music server."), "muted")
        hint.setWordWrap(True)
        self.contents.addWidget(hint)
        self.contents.addStretch(1)
        self.refresh_servers()

    def refresh_servers(self, key=None):
        key = key or self.select.currentData()
        self.select.clear()
        for profile in self.host.db.music_servers():
            self.select.addItem(profile.name, profile.id)
        if key:
            self.select.setCurrentIndex(max(0, self.select.findData(key)))
        self.browse.setEnabled(self.select.count() > 0)
        self.playlists.setEnabled(self.select.count() > 0)
        self.show_quality()

    def show_quality(self):
        key = self.select.currentData()
        self.quality.setEnabled(bool(key))
        self.quality.setCurrentIndex(self.quality.findData(bitrate_for(self.host.db, key) if key else 0))

    def change_quality(self):
        if key := self.select.currentData():
            self.host.db.configure("stream_kbps:" + key, self.quality.currentData())
            self.host.notify("Streaming quality saved for the next stream.")

    def import_playlist(self):
        from .server_playlist_ui import import_playlist

        key = self.select.currentData()
        profile = self.host.db.resolve_music_server(key) if key else None
        if profile is not None and (client := server_session(self.host, profile)):
            import_playlist(self.host, client)

    def open_profile(self, key, album_id=""):
        profile = next((profile for profile in self.host.db.music_servers() if profile.id == key), None)
        if profile is not None and (client := server_session(self.host, profile)):
            self.show_client(client, album_id)

    def connect_server(self):
        if client := sign_in(self.host):
            self.show_client(client, "")

    def show_client(self, client, album_id):
        self.refresh_servers(client.profile.id)
        if self.browser:
            self.browser.cancel_request()
        self.host.empty(self.contents)
        self.browser = ServerBrowser(self.host, client, album_id, embedded=True)
        self.contents.addWidget(self.browser, 1)

    def refresh_local(self):
        if self.browser:
            self.browser.refresh_local()
