"""Explicit previews for online metadata, cover art and lyrics."""
from __future__ import annotations

from queue import Empty, SimpleQueue
from sqlite3 import Error as DatabaseError
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QListWidget, QProgressDialog, QPlainTextEdit

from .library import PAGE
from .lyrics import load_lyrics, parse_lyrics
from .online import LookupError, online_client
from .tags import FIELDS, MULTIPLE, prepare_tags, validate_tags
from .ui import CheckBox, button, label, stack


def fetch(host, provider, action, *, timeout=15, message=None):
    """Run an on-demand request while the modal progress dialog pumps the event loop."""
    canceled = Event()
    results = SimpleQueue()

    def work():
        try:
            results.put((action(canceled), None))
        except (LookupError, OSError, ValueError, DatabaseError) as exc:
            results.put((None, str(exc)))

    dialog = QProgressDialog(host.text(message or "Looking up on {provider}…").format(provider=provider),
                             host.text("Cancel"), 0, 0, host)
    dialog.setWindowTitle(provider)
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    dialog.setMinimumDuration(0)
    dialog.canceled.connect(canceled.set)
    timer = QTimer(dialog)
    result = None
    deadline = monotonic() + timeout

    def finish():
        nonlocal result
        try:
            result, error = results.get_nowait()
        except Empty:
            if monotonic() >= deadline:
                canceled.set()
                dialog.reject()
                host.notify("Online lookup timed out.")
            return
        dialog.accept()
        if error:
            host.notify(error)

    timer.timeout.connect(finish)
    timer.start(45)
    Thread(target=work, name=f"Stoctave {provider}", daemon=True).start()
    dialog.exec()
    canceled.set()
    timer.stop()
    dialog.deleteLater()
    return result


class InlineLookup(QObject):
    """Run one cancellable request for a page and ignore results from older requests."""

    def __init__(self, parent):
        super().__init__(parent)
        self.pending = None
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.poll)
        parent.destroyed.connect(self.cancel)

    def start(self, action, finish, timeout=18):
        self.cancel()
        canceled, results = Event(), SimpleQueue()
        self.pending = canceled, results, finish, monotonic() + timeout

        def work():
            try:
                results.put((action(canceled), ""))
            except (OSError, ValueError, DatabaseError) as error:
                results.put((None, str(error)))

        self.timer.start()
        worker = Thread(target=work, name="Stoctave Explore lookup", daemon=True)
        worker.start()
        return worker, canceled

    def cancel(self, *_):
        if self.pending:
            self.pending[0].set()
            self.pending = None
        self.timer.stop()

    def poll(self):
        if self.pending is None:
            return
        _, results, finish, deadline = self.pending
        try:
            value, error = results.get_nowait()
        except Empty:
            if monotonic() < deadline:
                return
            value, error = None, "Online lookup timed out."
        self.cancel()
        finish(value, error)


def choose(host, title, entries):
    if not entries:
        host.notify("No matching online results.")
        return None
    dialog = QDialog(host)
    dialog.setWindowTitle(host.text(title))
    dialog.resize(580, 285)
    layout = stack(dialog, margins=14, spacing=7)
    choices = QListWidget()
    choices.setWordWrap(True)
    choices.addItems(entries)
    choices.setCurrentRow(0)
    choices.itemActivated.connect(dialog.accept)
    layout.addWidget(choices, 1)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return choices.currentRow() if dialog.exec() == QDialog.DialogCode.Accepted else None


def online_menu(host, anchor, track, album=None):
    from .ui import PlayerMenu

    menu = PlayerMenu(host)
    menu.addAction(host.text("Look up details…"), lambda: lookup(host, track, album, "details"))
    menu.addAction(host.text("Edit MusicBrainz search…"), lambda: edit_search(host, track, album))
    menu.addAction(host.text("Retry MusicBrainz lookup…"), lambda: lookup(host, track, album, "details", retry=True))
    menu.addAction(host.text("Find cover…"), lambda: lookup(host, track, album, "cover"))
    if album is None:
        menu.addAction(host.text("Find lyrics…"), lambda: lookup(host, track, None, "lyrics"))
        menu.addAction(host.text("Edit LRCLIB search…"), lambda: edit_search(host, track, None, lyrics=True))
        if not track.streamed:
            menu.addAction(host.text("Identify this file…"), lambda: identify_file(host, track))
            menu.addAction(host.text("Write library details to file…"), lambda: write_details(host, track))
        elif track.server_id == "audius":
            menu.addAction(host.text("Open track page for downloads…"), lambda: open_track_page(host, track))
            menu.addAction(host.text("Import downloaded audio…"), host.pick_files)
    from .extensions import installed, search
    for spec, enabled in installed(host.db).values():
        if enabled:
            menu.addAction(f"{spec['name']} · {spec['kind']} ↗",
                           lambda checked=False, item=spec: search(host, item, track))
    menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))


def open_track_page(host, track):
    from .audius import Audius
    from .connectivity import open_link
    service = Audius(online_client(host))
    link = fetch(host, "Audius", lambda stop: service.track_page(track.remote_id, stop))
    if link:
        open_link(host, link)


def alternate_search(host, track):
    from .extensions import installed, search
    options = [item for item, enabled in installed(host.db).values() if enabled and item["kind"] == "metadata"]
    if not options:
        host.notify("No MusicBrainz match. Try Edit MusicBrainz search with a shorter title or artist.")
        return
    choice = choose(host, "Search another source", [item["name"] for item in options])
    if choice is not None:
        search(host, options[choice], track)


def identify_file(host, track):
    from shutil import which
    from PySide6.QtWidgets import QLineEdit
    from .fingerprint import matches

    helper = which("fpcalc")
    if not helper or track.cue_path:
        host.notify("Using tag search. File identification requires fpcalc and a standalone audio file.")
        lookup(host, track, None, "details")
        return
    dialog = QDialog(host)
    dialog.setWindowTitle(host.text("Identify this file"))
    dialog.resize(min(440, host.screen().availableGeometry().width()-32), 280)
    layout = stack(dialog, margins=16, spacing=8)
    hint = label(host.text("Send the audio fingerprint and duration to AcoustID. Keys are used once. "
                           "Leave both fields empty to search MusicBrainz by tags."), "muted")
    hint.setWordWrap(True)
    layout.addWidget(hint)
    app_key, user_key = QLineEdit(), QLineEdit()
    for entry, title in ((app_key, "Application key"), (user_key, "User key if required")):
        entry.setAccessibleName(host.text(title))
        entry.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(label(host.text(title)))
        layout.addWidget(entry)
    actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    actions.accepted.connect(dialog.accept)
    actions.rejected.connect(dialog.reject)
    layout.addWidget(actions)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    key, user = app_key.text().strip(), user_key.text().strip()
    app_key.clear()
    user_key.clear()
    dialog.deleteLater()
    if not accepted:
        return
    if not key and not user:
        lookup(host, track, None, "details")
        return
    if not key or max(len(key), len(user)) > 128:
        host.notify("Check the AcoustID application and user keys.")
        return
    client = online_client(host)
    options = fetch(host, "AcoustID", lambda stop: matches(
        client, helper, track.source_path or track.path, key, stop, user_key=user), timeout=38,
        message="Identifying this audio file…")
    if options is None:
        return
    selected = choose(host, "Choose a recording", [caption for _, caption in options])
    if selected is not None:
        lookup(host, track, None, "details", identified=options[selected][0])


def edit_search(host, track, album, *, lyrics=False):
    from dataclasses import replace
    from PySide6.QtWidgets import QFormLayout, QLineEdit

    dialog = QDialog(host)
    dialog.setWindowTitle(host.text("Edit LRCLIB search" if lyrics else "Edit MusicBrainz search"))
    form = QFormLayout(dialog)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    fields = {}
    for key, caption in (("title", "Title"), ("artist", "Artist"), ("album", "Album")):
        if lyrics and key == "album":
            continue
        field = QLineEdit(getattr(track, key))
        field.setMaxLength(150)
        fields[key] = field
        form.addRow(host.text(caption), field)
    recording = QLineEdit()
    recording.setMaxLength(100)
    if not lyrics:
        form.addRow(host.text("Recording URL or ID (optional)"), recording)
    hint = label(host.text("Search terms only. Review changes before applying them."), "muted")
    hint.setWordWrap(True)
    form.addRow(hint)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    submit = buttons.button(QDialogButtonBox.StandardButton.Ok)
    submit.setText(host.text("Search"))

    def update_fields():
        direct = bool(recording.text().strip())
        for field in fields.values():
            field.setEnabled(not direct)
        submit.setEnabled(direct or bool(fields["title"].text().strip()))

    update_fields()
    fields["title"].textChanged.connect(update_fields)
    recording.textChanged.connect(update_fields)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    dialog.resize(min(500, host.screen().availableGeometry().width() - 32), dialog.sizeHint().height())
    if dialog.exec() == QDialog.DialogCode.Accepted:
        terms = replace(track, **{key: field.text().strip() for key, field in fields.items()})
        if lyrics:
            lookup_lyrics(host, online_client(host), track, alternate=True, terms=terms)
        else:
            lookup(host, track, album, "details", retry=True, terms=terms, identified=recording.text().strip())
    dialog.deleteLater()


def lookup(host, track, album, kind, *, retry=False, identified=None, terms=None):
    from hashlib import sha256

    client = online_client(host)
    if kind == "lyrics":
        lookup_lyrics(host, client, track)
        return
    release = host.db.online_details(track.id)[0]
    pick = None
    if kind != "cover" or not release:
        days = host.settings.get("metadata_miss_days", 30)
        search = terms or track
        key = sha256(client.recording_url(search).encode()).hexdigest()

        def recordings(stop):
            if identified:
                return client.recording_releases(identified, track, stop)
            if retry:
                host.db.write("DELETE FROM musicbrainz_misses WHERE query=?", (key,))
            elif days and host.db.musicbrainz_miss(key):
                raise LookupError("MusicBrainz recently returned no matches. Use Retry MusicBrainz lookup to check again.")
            return client.recordings(search, stop, cache=not retry,
                                     confirmed_miss=(lambda: host.db.remember_musicbrainz_miss(key, days)) if days else None)

        matches = fetch(host, "MusicBrainz", recordings, timeout=30)
        if matches is None:
            return
        if not matches:
            alternate_search(host, search)
            return
        selected = choose(host, "Choose a MusicBrainz release", [caption for _, caption, _ in matches])
        if selected is None:
            return
        release, _, pick = matches[selected]
    tracks = [track]
    if album is not None:
        tracks = []
        for offset in range(0, 501, PAGE):
            tracks.extend(host.db.tracks(group=("album", album), sort="album", offset=offset, limit=PAGE))
            if len(tracks) < offset + PAGE:
                break
        if not any(item.id == track.id for item in tracks) or len(tracks) > 500:
            host.notify("The album changed or exceeds 500 tracks. Open it again or look up individual songs.")
            return
    if kind == "cover":
        data = fetch(host, "Cover Art Archive", lambda stop: client.cover(release, stop))
        if data is None:
            return
        if not preview_cover(host, data, len(tracks)):
            return
        try:
            cover = host.db.store_artwork(data)
        except (OSError, ValueError) as exc:
            host.notify(str(exc))
            return
        apply(host, tracks, album, release=release, cover=cover)
    else:
        fields = preview_details(host, track, pick, len(tracks), album is not None, release)
        if fields is not None:
            apply(host, tracks, album, fields=fields, release=release, recording=pick.get("recording_id") if album is None else None)


def preview_details(host, track, proposed, count, album, release):
    from .matching import evidence
    dialog = QDialog(host)
    dialog.setWindowTitle(host.text("Preview library details"))
    from PySide6.QtWidgets import QScrollArea, QWidget
    size = host.screen().availableGeometry()
    dialog.resize(min(540, size.width()-32), min(520, size.height()-48))
    outer = stack(dialog, margins=15, spacing=8)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    panel = QWidget()
    layout = stack(panel, margins=2, spacing=8)
    scroll.setWidget(panel)
    outer.addWidget(scroll, 1)
    layout.addWidget(label(host.text("Apply selected fields to {count} library track(s).").format(count=count), "muted"))
    conflicts = evidence(track, proposed)
    recording = proposed.get("recording_id") or "Unknown"
    lines = [f"MusicBrainz · {host.text('Recording')} {recording}", f"{host.text('Release')} {release}",
             host.text("Catalog only. Writing audio tags is a separate action.")]
    if conflicts:
        lines.append(host.text("Conflicting fields") + " — " + ", ".join(conflicts))
    context = label("\n".join(lines), "muted")
    context.setWordWrap(True)
    layout.addWidget(context)
    boxes = {}
    for _, title, field in FIELDS:
        if album and field not in ("album", "album_artist", "year"):
            continue
        value = proposed.get(field)
        if not value or value == getattr(track, field):
            continue
        source = "Recording" if field in ("artist", "title") else "Release"
        row = label(f"{host.text(title)}  ·  {host.text(source)}  ·  {getattr(track, field) or '—'}  →  {value}")
        row.setTextFormat(Qt.TextFormat.PlainText)
        row.setWordWrap(True)
        check = CheckBox(host.text("Apply {field}").format(field=host.text(title)))
        check.setChecked(not getattr(track, field) and count == 1)
        layout.addWidget(row)
        layout.addWidget(check)
        boxes[field] = check
    if track.server_id:
        note = label(host.text("Selected fields replace the local match. Provider credits stay unchanged."), "muted")
        note.setWordWrap(True)
        layout.addWidget(note)
    if not boxes:
        layout.addWidget(label(host.text("The details already match. Apply to remember the release for artwork."), "muted"))
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    outer.addWidget(buttons)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return {field: proposed[field] for field, check in boxes.items() if check.isChecked()}
    return None


def preview_cover(host, data, count, *, photo=None):
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 10_000_000:
        host.notify("The provider returned an invalid cover image.")
        return False
    height = max(96, min(300, host.screen().availableGeometry().height() - 275)) if photo else 300
    reader.setScaledSize(size.scaled(QSize(300, height), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        host.notify("The provider returned an invalid cover image.")
        return False
    dialog = QDialog(host)
    dialog.setWindowTitle("Wikimedia Commons" if photo else host.text("Preview cover from Cover Art Archive"))
    layout = stack(dialog, margins=15, spacing=10)
    artwork = label()
    artwork.setPixmap(QPixmap.fromImage(image))
    layout.addWidget(artwork, 0, Qt.AlignmentFlag.AlignHCenter)
    if photo:
        from .connectivity import open_link
        from PySide6.QtWidgets import QScrollArea
        artist, title, credit, source = photo
        details = label(host.text("Use this photo for {artist}?").format(artist=artist) + "\n" + title + "\n" + credit)
        details.setWordWrap(True)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(details)
        layout.addWidget(scroll, 1)
        layout.addWidget(button(host.text("Photo source and license"), lambda: open_link(host, source), style="flat"))
        screen = host.screen().availableGeometry()
        dialog.resize(min(510, screen.width()-32), min(620, screen.height()-48))
    else:
        layout.addWidget(label(host.text("Set this cover for {count} library track(s).").format(count=count), "muted"))
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return dialog.exec() == QDialog.DialogCode.Accepted


def lookup_lyrics(host, client, track, *, alternate=False, terms=None):
    if not alternate and (parse_lyrics(host.db.lyrics_for(track.id)[0]) or (not track.streamed and load_lyrics(track))):
        host.notify("This track already has local lyrics.")
        return
    results = []
    if terms is None and (profile := host.server_profile(track)):
        from .server_browser import server_session

        server = server_session(host, profile)
        if server is None:
            return

        def server_lyrics(stop):
            try:
                return server.lyrics(track, stop)
            except LookupError:
                return []

        results = fetch(host, profile.name, server_lyrics)
        if results is None:
            return
    if results:
        picker_title = "Choose server lyrics"
    else:
        picker_title = "Choose lyrics from LRCLIB"
        search = terms or track
        results = fetch(host, "LRCLIB", lambda stop: client.lyrics(search, stop))
        if results == []:
            host.notify(host.text("No lyrics found. Try Edit LRCLIB search…") + " — " +
                        " · ".join(filter(None, (search.title, search.artist))))
            return
        if results is None:
            return
    selected = choose(host, picker_title, [caption for caption, _ in results])
    if selected is None:
        return
    caption, words = results[selected]
    dialog = QDialog(host)
    dialog.resize(480, 400)
    dialog.setWindowTitle(host.text("Preview lyrics"))
    layout = stack(dialog, margins=15, spacing=8)
    heading = label(caption, "muted")
    heading.setWordWrap(True)
    layout.addWidget(heading)
    preview = QPlainTextEdit()
    preview.setReadOnly(True)
    preview.setPlainText("\n".join(line for _, line in parse_lyrics(words)))
    layout.addWidget(preview, 1)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        apply(host, [track], None, lyrics=words,
              lyrics_provider="Music server" if picker_title == "Choose server lyrics" else "LRCLIB")


def write_details(host, track):
    if track.cue_path:
        host.notify("Edit the CUE sheet for logical track metadata, or select the source file to edit its tags.")
        return
    allowed = {"title", "artist", "album", "album_artist", "year"}
    try:
        values = {key: str(getattr(track, field)) for key, _, field in FIELDS if field in allowed}
        fields = validate_tags({key: value.replace(" · ", "; ") if key in MULTIPLE else value
                                for key, value in values.items()})
    except ValueError as exc:
        host.notify(str(exc))
        return
    host.run_library_job(lambda stop, progress: prepare_tags([track.path], fields, stop, progress),
                         "Reading current tags…", host.preview_tags)


def apply(host, tracks, album, **changes):
    from PySide6.QtWidgets import QMessageBox
    try:
        if changes.get("release") or changes.get("recording"):
            slots = ",".join("?" for _ in tracks)
            current = {key: (edition, song) for key, edition, song in host.db.query(
                f"SELECT track,release_id,recording_id FROM online_details WHERE track IN ({slots})",
                tuple(track.id for track in tracks))}
            conflicts = sum(bool((edition and changes.get("release") and edition != changes["release"])
                                 or (song and changes.get("recording") and song != changes["recording"]))
                            for edition, song in current.values())
            if conflicts:
                answer = QMessageBox.question(host, host.text("Replace saved match?"),
                    host.text("This selection replaces a saved recording or release ID on {count} track(s). "
                              "Replace those identifiers?").format(count=conflicts),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return
            changes["confirmed_ids"] = current
        host.db.apply_online_details(tracks, **changes)
    except (OSError, ValueError, DatabaseError) as exc:
        host.notify(str(exc))
        return
    host.reload_current()
    if host.current and changes.get("lyrics") is not None and host.current.id == tracks[0].id:
        host.lyrics = host.track_lyrics(host.current)
        host.update_inspector()
    host.refresh_mode()
    if album is not None and changes.get("fields"):
        fresh = host.db.track(tracks[0].id)
        host.navigate("Album", host.db.edition_key(fresh.id))
    else:
        host.capture_page()
        host.render()
    host.notify("Online selection saved to the library.")
