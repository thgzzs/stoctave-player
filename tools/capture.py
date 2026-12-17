"""Capture Stoctave's Qt window with generated reference recordings."""
from __future__ import annotations

import argparse
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from stoctave.app import Window
from stoctave.library import Catalog, MusicServer
from stoctave.playback import AudioEngine, Gst


def until(test):
    end = time.monotonic() + 65
    while time.monotonic() < end:
        if test():
            return
        QApplication.processEvents()
        time.sleep(.04)
    raise RuntimeError("Timed out waiting for the screenshot workflow.")


def capture(window, destination):
    QTest.qWait(250)
    frame = window.grab()
    if getattr(window, "equalizer_popup", None) and window.equalizer_popup.isVisible():
        popup = window.equalizer_popup
        painter = QPainter(frame)
        painter.drawPixmap(window.mapFromGlobal(popup.mapToGlobal(QPoint())), popup.grab())
        painter.end()
    if not frame.save(str(destination), "WEBP", 89):
        raise OSError(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixtures", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    destination = args.output.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setStyle("Fusion")
    Gst.init(None)
    with tempfile.TemporaryDirectory() as directory:
        db = Catalog(directory)
        db.configure("preferences", {"language": "en"})
        sink = Gst.ElementFactory.make("fakesink")
        sink.set_property("sync", True)
        window = Window(db, AudioEngine(sink))
        window.resize(1440, 900)
        window.show()
        capture(window, destination / "stoctave-first-launch.webp")
        window.add_root(str(args.fixtures.resolve()))
        until(lambda: window.scan_thread is None and len(db.tracks()) > 0)
        tracks = db.tracks(group=("album", ("After the Rain", "Iona Grey")), sort="album")
        playlist_key = None
        for name, ids in (
            ("Late hours", [track.id for track in db.tracks(sort="artist", limit=8)]),
            ("Studio references", [track.id for track in db.tracks(limit=6)]),
        ):
            key = db.write("INSERT INTO playlists(name) VALUES (?)", (name,))
            db.playlist_add(key, ids)
            if playlist_key is None:
                playlist_key = key
        for track in db.tracks(sort="added", limit=7):
            db.mark_played(track.id)
        window.play_collection([track.id for track in tracks])
        until(lambda: window.position > 700)
        until(lambda: any(window.seekbar.peaks))
        window.toggle_favorite(window.current.id)
        db.mark_played(window.current.id)
        window.seekbar.setValue(5650)
        window.notify("")
        window.render()
        capture(window, destination / "stoctave-library.webp")
        window.navigate("Artists")
        capture(window, destination / "stoctave-artists.webp")
        window.navigate("Track", window.current.id)
        capture(window, destination / "stoctave-track.webp")
        window.show_inspector("Lyrics")
        capture(window, destination / "stoctave-lyrics.webp")
        window.toggle_inspector()
        db.station("https://stream.radioparadise.com/mp3-192", "Radio Paradise", saved=True)
        window.navigate("Explore")
        capture(window, destination / "stoctave-explore.webp")
        window.explore_page.switch("Radio")
        capture(window, destination / "stoctave-radio.webp")
        db.save_music_server(MusicServer("demo", "Studio library", "https://music.example", "listener"))
        window.explore_page.switch("Music servers")
        capture(window, destination / "stoctave-servers.webp")

        def modal(name):
            dialog = app.activeModalWidget()
            try:
                capture(dialog, destination / f"stoctave-{name}.webp")
            finally:
                dialog.reject()

        QTimer.singleShot(200, lambda: modal("sync"))
        window.configure_listenbrainz(window)
        window.preferences()
        from stoctave.connectivity import diagnostics
        tabs = window.settings_view.tabs
        tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabText(i) == "Library"))
        capture(window, destination / "stoctave-privacy.webp")
        QTimer.singleShot(200, lambda: modal("connections"))
        diagnostics(window, window.settings_view)
        tabs.setCurrentIndex(window.settings_view.about_tab)
        capture(window, destination / "stoctave-about.webp")
        window.leave_preferences()
        window.navigate("Playlist", playlist_key)
        capture(window, destination / "stoctave-playlist.webp")
        window.navigate("Album", ("After the Rain", "Iona Grey"))
        window.show_inspector("Queue")
        capture(window, destination / "stoctave-album-queue.webp")
        window.resize(780, 650)
        window.navigate("Group", ("artist", "Iona Grey"))
        capture(window, destination / "stoctave-rail.webp")
        window.resize(900, 650)
        window.navigate("Songs")
        capture(window, destination / "stoctave-compact.webp")
        window.resize(480, 840)
        window.navigate("Albums")
        capture(window, destination / "stoctave-portrait.webp")
        window.toggle_focus()
        capture(window, destination / "stoctave-focus-portrait.webp")
        window.resize(1280, 500)
        capture(window, destination / "stoctave-focus-wide.webp")
        window.toggle_focus()
        window.resize(1680, 940)
        window.settings.update(theme="Light", scale=115, language="en")
        window.build()
        window.navigate("Home")
        capture(window, destination / "stoctave-light.webp")
        window.toggle_repeat()
        window.toggle_repeat()
        window.toggle_focus()
        capture(window, destination / "stoctave-focus.webp")
        window.toggle_equalizer()
        preset = window.equalizer_popup.preset
        preset.setCurrentIndex(preset.findData("Warm"))
        capture(window, destination / "stoctave-equalizer.webp")
        window.equalizer_popup.close()
        window.close()


if __name__ == "__main__":
    main()
