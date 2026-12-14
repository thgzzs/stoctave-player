"""Session-scoped listening history controls and a single outbound dispatcher."""
from __future__ import annotations

import json
from sqlite3 import DatabaseError
from threading import Lock, Thread
from time import monotonic, time, time_ns

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QFrame, QInputDialog, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QScrollArea)

from .listenbrainz import (ElapsedListen, ListenBrainz, MAX_FAILURES, Rejected, backoff, cooling, deliver,
                           metadata_text, profile_route, queue_listen, submission_metadata)
from .connectivity import offline
from .lookup import InlineLookup, fetch
from .settings import SettingCheck
from .ui import ActionGrid, ChoiceBox, button, label, stack


class ListenSync(QObject):
    stored = Signal()

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.client = ListenBrainz()
        self.upload = InlineLookup(self)
        self.dispatch_lock = Lock()
        self.timer = QTimer(self, interval=15_000)
        self.timer.timeout.connect(self.flush)
        self.stored.connect(self.wake)
        self.generation = 0
        self.account = self.token = ""
        self.routes = {}
        self.servers = {}
        self.now_playing = False
        self.sending_now = False
        self.reset_track()

    def start(self, account, token):
        self.disconnect_account()
        self.account, self.token = account, token
        self.routes[""] = account, self.client, token
        self.schedule()

    def disconnect_account(self):
        self.account = self.token = ""
        for key in list(self.routes):
            if not key.startswith("server:"):
                self.disable(key)
        self.schedule()

    def disable(self, route):
        self.routes.pop(route, None)
        self.servers = {key: value for key, value in self.servers.items() if value != route}
        if self.target and self.target[0] == route:
            self.silence()
            self.suspended = self.target
            self.target = None

    def set_server(self, profile, choice, client=None):
        source = profile_route(profile)
        if source in self.servers:
            self.disable(self.servers[source])
        if choice == "server" and client and profile_route(client.profile) == source:
            self.routes[source] = profile.username, client, ""
            self.servers[source] = source
        elif choice == "direct" and self.account:
            route = profile_route(profile, direct=True)
            self.routes[route] = self.routes[""]
            self.servers[source] = route
        self.schedule()

    def schedule(self):
        if self.suspended:
            route, account = self.suspended
            if route in self.routes and self.routes[route][0] == account:
                self.target, self.suspended = self.suspended, None
                self.announce = True
        self.upload.cancel()
        self.sending_now = False
        self.wake()

    def wake(self):
        self.generation += 1
        if not self.routes or offline.is_set():
            self.timer.stop()
            return
        self.timer.start()
        self.flush()

    def stop(self):
        self.routes.clear()
        self.servers.clear()
        self.account = self.token = ""
        self.now_playing = False
        self.reset_track()
        self.schedule()

    def silence(self):
        self.listen.previous = None
        self.notice = None
        if self.sending_now:
            self.upload.cancel()
            self.sending_now = False

    def reset_track(self):
        self.listen = ElapsedListen()
        self.silence()
        self.history_event = None
        self.target = self.suspended = None
        self.announce = True
        self.bound = False
        self.track = None

    def bind(self, track):
        # Resolve portable aliases once. Relinking or changing accounts later
        # cannot redirect an occurrence that has already begun.
        self.bound = True
        route = ""
        if track.server_id and track.server_id not in ("audius", "jamendo"):
            profile = self.host.db.resolve_music_server(track.server_id)
            route = self.servers.get(profile_route(profile)) if profile else None
        if route in self.routes:
            self.target = route, self.routes[route][0]
            self.track = track

    def observe(self, track, position, now, playing):
        if not playing or track.live or not self.routes:
            self.silence()
            return
        if not self.bound:
            self.bind(track)
        if not self.target or self.listen.queued and not self.announce:
            return
        route, account = self.target
        track = self.track
        eligible = self.listen.advance(position, now, time_ns() // 1_000_000, track.duration,
                                       server=route.startswith("server:"))
        if self.announce and self.listen.heard:
            self.announce = False
            if self.now_playing:
                self.notice = (now + 8, route, track)
                self.flush()
        if eligible and self.history_event:
            self.listen.queued = True
            catalog, event, listen = self.host.db, self.history_event, self.listen

            def store():
                try:
                    if queue_listen(catalog, account, event, track, listen.started_at_ms, route=route,
                                    playback_id=listen.playback_id):
                        self.stored.emit()
                except (OSError, DatabaseError, RuntimeError):
                    return

            Thread(target=store, name="Stoctave listen queue", daemon=True).start()

    def flush(self):
        if offline.is_set() or not self.routes or self.upload.pending is not None or self.dispatch_lock.locked():
            return
        catalog = self.host.db
        routes = self.routes.copy()
        generation = self.generation
        notice, self.notice = self.notice, None
        self.sending_now = bool(notice)

        def send(stop):
            with self.dispatch_lock:
                if stop.is_set():
                    return None
                if notice:
                    deadline, route, track = notice
                    account, client, token = routes[route]
                    if cooling(catalog, account, route, int(time())) or stop.is_set() or monotonic() >= deadline:
                        return None
                    try:
                        if route.startswith("server:"):
                            if metadata_text(track.remote_id):
                                client.scrobble(track.remote_id, None, stop)
                        elif entry := submission_metadata(track, ""):
                            client.playing_now(token, entry, stop)
                    except Rejected as error:
                        if error.status in (429, 503):
                            backoff(catalog, account, route, int(time()) + max(10, error.delay), int(time()))
                        if route.startswith("server:") and error.status in (403, 404, 405, 501):
                            return route, "permission" if error.status == 403 else "unsupported"
                        if error.status in (401, 403):
                            return route, "credentials"
                    return None
                # Select the oldest eligible item across connected destinations.
                rows = catalog.query("""SELECT route,account,min(next_attempt) FROM listenbrainz_pending
                    WHERE delivery_unconfirmed=0 AND attempts<? GROUP BY route,account ORDER BY min(event)""",
                                     (MAX_FAILURES,))
                waiting = False
                for route, account, due in rows:
                    if route not in routes or routes[route][0] != account or stop.is_set():
                        continue
                    waiting = True
                    if due <= time():
                        _, client, token = routes[route]
                        result = deliver(catalog, account, token, client, stop, route=route)
                        if result:
                            return route, result
                return None if waiting else ("", "idle")

        def done(result, error):
            self.sending_now = False
            if result and result[1] == "idle" and generation == self.generation:
                self.timer.stop()
            if result and result[1] in ("credentials", "permission", "unsupported"):
                route, reason = result
                if route.startswith("server:"):
                    self.disable(route)
                    self.host.notify({"credentials": "Server history paused. Sign in again.",
                                      "permission": "Server history paused. Permission denied.",
                                      "unsupported": "This server does not support listening history."}[reason])
                    if not self.routes:
                        self.timer.stop()
                else:
                    self.disconnect_account()
                    self.host.notify("ListenBrainz sign-in expired. Reconnect from Listening history.")
            if self.notice or generation != self.generation:
                self.flush()

        self.upload.start(send, done, timeout=9)

    def settings(self, parent):
        from .server_browser import server_session

        host = self.host
        dialog = QDialog(parent)
        dialog.setWindowTitle(host.text("Listening history sync"))
        bounds = host.screen().availableGeometry()
        dialog.resize(min(640, bounds.width() - 28), min(700, bounds.height() - 64))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        stack(dialog).addWidget(scroll)
        body = QFrame()
        body.setObjectName("surface")
        scroll.setWidget(body)
        layout = stack(body, margins=16, spacing=9)
        layout.addWidget(label("ListenBrainz", "heading"))

        def hint(message):
            line = label(host.text(message), "muted")
            line.setWordWrap(True)
            layout.addWidget(line)

        hint("Connect to share artist, title, album, start time and recording ID for eligible plays. "
             "Tokens and sharing choices last only for this session. Pending listens stay on this device.")
        status = label("", "muted")
        status.setTextFormat(Qt.TextFormat.PlainText)
        status.setWordWrap(True)
        layout.addWidget(status)

        def connect():
            token, accepted = QInputDialog.getText(dialog, "ListenBrainz", host.text("User token from ListenBrainz settings"),
                                                   QLineEdit.EchoMode.Password)
            if accepted and token.strip():
                value = token.strip()
                account = fetch(host, "ListenBrainz", lambda stop: self.client.validate(value, stop))
                if account:
                    self.start(account, value)
                    refresh()

        def disconnect():
            self.disconnect_account()
            refresh()

        pause = button(host.text("Disconnect"), disconnect, style="flat")
        layout.addWidget(ActionGrid([button(host.text("Connect…"), connect), pause]))
        profiles = {p.id: p for p in host.db.music_servers()}
        if profiles:
            layout.addWidget(label(host.text("Music servers"), "section"))
            hint("Choose one route per server for new plays. A server may forward listens to other services. "
                 "Reconnect to the original destination to resume pending uploads.")
            servers, choices = ChoiceBox(), ChoiceBox()
            servers.setAccessibleName(host.text("Music server"))
            choices.setAccessibleName(host.text("Listening history sync"))
            for profile in profiles.values():
                servers.addItem(f"{profile.name} · {profile.username}", profile.id)
            for title, key in (("Off", "off"), ("Send to server", "server"), ("Send directly to ListenBrainz", "direct")):
                choices.addItem(host.text(title), key)
            layout.addWidget(servers)
            layout.addWidget(choices)

            def reflect():
                source = profile_route(profiles[servers.currentData()])
                active = self.servers.get(source)
                choices.setCurrentIndex(0 if not active else 1 if active == source else 2)

            def choose():
                profile = profiles[servers.currentData()]
                choice = choices.currentData()
                if choice == "direct" and not self.account:
                    QMessageBox.information(dialog, "ListenBrainz", host.text("Connect to ListenBrainz first."))
                elif choice == "server":
                    if client := server_session(host, profile):
                        self.set_server(profile, choice, client)
                else:
                    self.set_server(profile, choice)
                refresh()

            servers.currentIndexChanged.connect(reflect)
            choices.activated.connect(choose)
        live = SettingCheck(host.text("Also share Now Playing while listening"))
        live.setChecked(self.now_playing)

        def toggle(enabled):
            self.now_playing = enabled
            if not enabled:
                self.silence()

        live.toggled.connect(toggle)
        layout.addWidget(live)
        counts = label("", "muted")
        counts.setWordWrap(True)
        layout.addWidget(counts)
        pending = QListWidget()
        pending.setMinimumHeight(96)
        pending.setAccessibleName(host.text("Pending listens"))
        layout.addWidget(pending, 1)

        def clear():
            question = host.text("Clear pending uploads for all accounts on this device? Local listening history stays in place.")
            if QMessageBox.question(dialog, "ListenBrainz", question) == QMessageBox.StandardButton.Yes:
                host.db.write("DELETE FROM listenbrainz_pending")
                host.db.configure("discarded_listens", 0)
                refresh()

        def selected():
            item = pending.currentItem()
            return item.data(Qt.ItemDataRole.UserRole) if item else None

        def can_retry(entry):
            if not entry or self.upload.pending is not None or self.dispatch_lock.locked():
                return False
            _, route, account, attempts, unconfirmed, _ = entry
            return (route in self.routes and self.routes[route][0] == account
                    and (unconfirmed or attempts >= MAX_FAILURES))

        def update_selection():
            retry_button.setEnabled(bool(can_retry(selected())) and not offline.is_set())
            remove_button.setEnabled(bool(selected()) and not self.dispatch_lock.locked())

        def remove():
            entry = selected()
            if entry and QMessageBox.question(dialog, host.text("Remove listen"),
                    host.text("Remove this upload and keep local history?")) == QMessageBox.StandardButton.Yes:
                host.db.write("""DELETE FROM listenbrainz_pending WHERE event=? AND route=? AND account=?
                    AND attempts=? AND delivery_unconfirmed=? AND claim=?""", entry)
                refresh()

        def retry():
            entry = selected()
            if not can_retry(entry):
                return
            event, route, account, attempts, unconfirmed, claim = entry
            if unconfirmed:
                question = host.text("Check your history first. Retrying a listen that was accepted may create a duplicate. Retry?")
                if QMessageBox.question(dialog, "ListenBrainz", question) != QMessageBox.StandardButton.Yes:
                    return
            if can_retry(entry):
                host.db.write("""UPDATE listenbrainz_pending SET attempts=0,delivery_unconfirmed=0,claim='',next_attempt=0
                    WHERE event=? AND route=? AND account=? AND attempts=? AND delivery_unconfirmed=? AND claim=?""", entry)
                self.wake()
                refresh()

        last_rows = None

        def refresh():
            nonlocal last_rows
            status.setText(host.text("Connected as {account}").format(account=self.account) if self.account
                           else host.text("ListenBrainz disconnected"))
            if profiles and not choices.view().isVisible():
                reflect()
            pause.setEnabled(bool(self.account))
            rows = host.db.query("""SELECT event,route,account,payload,attempts,delivery_unconfirmed,claim
                                   FROM listenbrainz_pending ORDER BY event DESC""")
            from .listenbrainz import CAPACITY
            uncertain = sum(row[5] for row in rows)
            failed = sum(row[4] >= MAX_FAILURES and not row[5] for row in rows)
            summary = host.text("{used}/{limit} uploads · {pending} pending · {failed} failed · {held} unconfirmed").format(
                used=len(rows), limit=CAPACITY, pending=len(rows)-failed-uncertain, failed=failed, held=uncertain)
            if discarded := host.db.setting("discarded_listens", 0):
                summary += " · " + host.text("{count} discarded at capacity").format(count=discarded)
            if offline.is_set():
                summary += " · " + host.text("Paused offline")
            counts.setText(summary)
            if rows == last_rows:
                update_selection()
                return
            last_rows = rows
            previous = selected()
            pending.clear()
            names = {profile_route(p): p.name for p in profiles.values()}
            names.update({profile_route(p, direct=True): f"{p.name} → ListenBrainz" for p in profiles.values()})
            for event, route, account, payload, attempts, unconfirmed, claim in rows:
                try:
                    track = json.loads(payload)["track_metadata"]
                    title, artist = track["track_name"], track["artist_name"]
                except (KeyError, TypeError, ValueError):
                    title, artist = host.text("Invalid saved listen"), ""
                state = host.text("Delivery unconfirmed" if unconfirmed else
                                  "Needs review" if attempts >= MAX_FAILURES else "Pending")
                destination = names.get(route, host.text("Music server") if route.startswith("server:") else "ListenBrainz")
                item = QListWidgetItem(" · ".join(str(v) for v in (title, artist, destination, account, state) if v))
                item.setData(Qt.ItemDataRole.UserRole, (event, route, account, attempts, unconfirmed, claim))
                pending.addItem(item)
                if previous and previous[0] == event:
                    pending.setCurrentItem(item)
            if not pending.count():
                placeholder = QListWidgetItem(host.text("No pending listens"))
                placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
                pending.addItem(placeholder)
            update_selection()

        retry_button = button(host.text("Retry selected listen…"), retry, style="flat")
        remove_button = button(host.text("Remove listen"), remove, style="flat")
        pending.currentItemChanged.connect(update_selection)
        layout.addWidget(ActionGrid([retry_button, remove_button, button(host.text("Clear pending uploads…"), clear, style="flat"),
                                     button(host.text("Close"), dialog.accept, style="flat")]))
        refresh()
        update = QTimer(dialog, interval=2500)
        update.timeout.connect(refresh)
        update.start()
        dialog.exec()
        update.stop()
        dialog.deleteLater()
