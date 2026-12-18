"""Exercise normal Qt controls against GStreamer using an isolated data directory."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from contextlib import ExitStack
from threading import Event
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QEnterEvent, QFocusEvent, QFont, QFontInfo, QFontMetrics, QImage, QWheelEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QListWidget, QPushButton, QScrollArea, QSystemTrayIcon

from stoctave import playback
from stoctave.app import Window
from stoctave.library import OFFLINE, Catalog, MusicServer, scan
from stoctave.lyric_view import LyricsView
from stoctave.playback import AudioEngine, Gst
from stoctave.ui import (QUEUE_DISPLAY, AlbumCard, AlbumDetailLayout, AlbumGrid, QueueList, Spectrum, THEMES, TransportSlider, WheelScroll,
                       contrast, spectrum_levels, theme_palette)


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg creates integration fixtures")
class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication(["Sonora tests"])

    def wait_for(self, condition, timeout=10, diagnostic=None):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if condition():
                return
            self.qt.processEvents()
            time.sleep(.025)
        note = diagnostic() if diagnostic else ""
        self.fail(f"Timed out waiting for the desktop workflow. {note}")

    def close_window(self, window):
        window.quit_player()
        self.wait_for(lambda: window.closed)
        self.qt.processEvents()

    def test_library_typography_and_detail_reflow_with_queue(self):
        artist = "A Long Ensemble Credit with 東京, Αθήνα, القاهرة and more performers"
        album = "An Extended Album Name With Multiple Editions · 東京 · القاهرة"
        title = "Long track title · 東京 · Αθήνα · القاهرة"
        Gst.init(None)
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            cover = QImage(32, 32, QImage.Format.Format_RGB32)
            cover.fill(0xff34aa94)
            self.assertTrue(cover.save(str(db.artwork / "cover.png")))
            audio_path = Path(directory) / "track.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=280:duration=10", str(audio_path)], check=True)
            for path, name, by, release, art, disc, number in (
                (audio_path, title, artist, album, "cover.png", 1, 2),
                (audio_path.with_name("part-two.wav"), "Part two", artist, album, "cover.png", 2, 1),
                (audio_path.with_name("edition.wav"), "Another release", artist, "Another edition", "", 1, 1),
                (audio_path.with_name("unknown.wav"), "Unknown credit", "", "", "", 0, 0),
            ):
                db.write("""INSERT INTO tracks(path,title,artist,album,album_artist,genre,year,disc,number,
                    mtime,size,codec,duration,rate,depth,channels,bitrate,artwork,added)
                    VALUES(?,?,?, ?,?,'Ambient','2024',?,?,0,0,'WAV',3723000,44100,16,1,0,?,0)""",
                         (str(path), name, by, release, by, disc, number, art))
            current = next(track for track in db.tracks() if track.title == title)
            queued = next(track for track in db.tracks() if track.title == "Part two")
            for theme in THEMES:
                for scale in (85, 100, 155):
                    with self.subTest(theme=theme, scale=scale), patch("socket.create_connection",
                                                                        side_effect=OSError("Offline")) as network:
                        db.configure("preferences", dict(theme=theme, scale=scale, reduce_motion=True,
                                                        waveform=False, inspector=True))
                        db.configure("session", {})
                        db.configure("play_offset", 0)
                        sink = Gst.ElementFactory.make("fakesink")
                        sink.set_property("sync", True)
                        window = Window(db, AudioEngine(sink))
                        try:
                            window.resize(1640, 900)
                            window.show()
                            window.play_track(current.id)
                            self.wait_for(lambda: window.is_playing and window.position > 40)
                            window.enqueue([queued.id, queued.id])
                            window.show_inspector("Queue")
                            state = window.queue.dump()
                            window.navigate("Artists")
                            self.qt.processEvents()
                            heading = next(label for label in window.page.findChildren(QLabel, "heading")
                                           if label.isVisible())
                            self.assertEqual(heading.text(), "Artists")
                            self.assertEqual((heading.font().pixelSize(), heading.font().weight()),
                                             (round(24 * scale / 100), QFont.Weight.DemiBold))
                            nav = next(control for control in window.rail.findChildren(QPushButton, "nav")
                                       if control.isVisible() and control.text() == "Artists")
                            self.assertTrue(nav.property("chosen"))
                            nav.setFocus(Qt.FocusReason.TabFocusReason)
                            self.assertTrue(nav.property("keyboardFocus"))
                            self.assertEqual((nav.font().pixelSize(), nav.font().weight()),
                                             (round(14 * scale / 100), QFont.Weight.Medium))
                            cards = [card for card in window.page.findChildren(AlbumCard) if card.isVisible()]
                            self.assertEqual(len(cards), 2)
                            self.assertTrue(any("Unknown artist · 1 track" == card.accessibleName() for card in cards))
                            window.toggle_artist_view()
                            self.qt.processEvents()
                            artists = next(view for view in window.page.findChildren(QListWidget, "collectionList")
                                           if view.isVisible())
                            self.assertFalse(db.setting("preferences")["artist_grid"])
                            self.assertTrue(window.album_grid)
                            artist_row = next(i for i in range(artists.count()) if artists.item(i).text() == artist)
                            artists.setCurrentRow(artist_row)
                            QTest.keyClick(artists, Qt.Key.Key_Return)
                            self.assertEqual(window.selection, ("Group", ("artist", artist)))
                            self.qt.processEvents()
                            releases = next(view for view in window.page.findChildren(QListWidget, "collectionList")
                                            if view.isVisible())
                            self.assertEqual(releases.count(), 2)
                            row = next(i for i in range(releases.count()) if releases.item(i).text() == album)
                            if scale == 100:
                                QTest.mouseClick(releases.viewport(), Qt.MouseButton.LeftButton,
                                                 pos=releases.visualItemRect(releases.item(row)).center())
                            else:
                                releases.setCurrentRow(row)
                                QTest.keyClick(releases, Qt.Key.Key_Return)
                            self.assertEqual(window.selection, ("Album", (album, artist, "")))
                            self.qt.processEvents()
                            detail = window.page.findChild(AlbumDetailLayout)
                            self.assertTrue(detail.wide)
                            play = next(control for control in detail.findChildren(QPushButton)
                                        if control.text() == "Play all")
                            self.assertEqual((play.font().pixelSize(), play.font().weight()),
                                             (round(13 * scale / 100), QFont.Weight.Medium))
                            table = window.active_table
                            model = table.model()
                            self.assertEqual([model.index(i, 0).data() for i in range(model.rowCount())], ["1·02", "2·01"])
                            self.assertEqual(model.index(0, 1).data(), title)
                            self.assertEqual(model.index(0, 2).data(), artist)
                            self.assertNotEqual(model.index(0, 1).data(Qt.ItemDataRole.ForegroundRole),
                                                model.index(1, 1).data(Qt.ItemDataRole.ForegroundRole))
                            for column, family, size in ((1, "Geist", 14), (2, "Geist", 13), (4, "Geist Mono", 11)):
                                font = model.index(0, column).data(Qt.ItemDataRole.FontRole)
                                self.assertEqual(QFontInfo(font).family(), family)
                                self.assertEqual(font.pixelSize(), round(size * scale / 100))
                            table.selectRow(1)
                            window.resize(max(940, window.ui_size(747)), 720)
                            window.show_inspector("Queue")
                            self.qt.processEvents()
                            self.assertFalse(detail.wide, f"Album content width: {detail.width()}")
                            self.assertTrue(window.inspector.isVisible())
                            self.assertIs(window.active_table, table)
                            self.assertTrue(table.selectionModel().isRowSelected(1, table.rootIndex()))
                            queue = next(view for view in window.inspector.findChildren(QueueList) if view.isVisible())
                            self.assertEqual(queue.count(), 2)
                            self.assertEqual(queue.itemDelegate().title_font.pixelSize(), round(14 * scale / 100))
                            self.assertEqual(queue.itemDelegate().credit_font.pixelSize(), round(13 * scale / 100))
                            self.assertEqual(QFontInfo(window.elapsed.font()).family(), "Geist Mono")
                            self.assertEqual(QFontInfo(window.format_button.font()).family(), "Geist Mono")
                            window.resize(820, 620)
                            self.qt.processEvents()
                            self.assertTrue(window.transport_mode[0])
                            self.assertEqual(window.song_title.font().pixelSize(), round(14 * scale / 100))
                            self.assertEqual(window.song_credit.font().pixelSize(), round(13 * scale / 100))
                            sizes = (window.elapsed.width(), window.remaining.width(), window.seekbar.geometry())
                            for position in (9_000, 60_000, 600_000, 3_600_000):
                                window.show_position(position)
                                self.qt.processEvents()
                                self.assertEqual((window.elapsed.width(), window.remaining.width(),
                                                  window.seekbar.geometry()), sizes)
                            self.assertEqual(window.queue.dump(), state)
                            self.assertEqual(window.current.id, current.id)
                            self.assertTrue(window.is_playing)
                            network.assert_not_called()
                        finally:
                            self.close_window(window)

    def test_discover_polish_settings_and_row_transport(self):
        Gst.init(None)
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            for title in ("First", "Second"):
                db.write("""INSERT INTO tracks(path,title,artist,album,album_artist,genre,year,disc,number,
                    mtime,size,codec,duration,rate,depth,channels,bitrate,artwork,added)
                    VALUES(?,?,'Artist','Album','Artist','','',0,0,0,0,'WAV',1000,0,0,0,0,'',0)""",
                    (str(Path(directory) / f"{title}.wav"), title))
            first, second = db.tracks()
            window = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
            try:
                window.resize(980, 650)
                window.show()
                window.navigate("Explore")
                self.assertTrue(any(label.text() == "Discover" for label in window.explore_page.findChildren(QLabel)))
                window.preferences()
                page = window.settings_view
                self.qt.processEvents()
                sizes = [button.mapTo(page, QPoint()).y() for button in page.findChildren(QPushButton)
                         if button.accessibleName() in ("Lavender", "Sea glass", "Sky", "Amber", "Rose", "Mint")]
                self.assertEqual(len(sizes), 6)
                self.assertEqual(len(set(sizes)), 1)
                page.choose_accent("#6240c0")
                self.assertEqual(page.accent_button.text().lower(), theme_palette(page.theme.currentData(), "#6240c0")["accent"])
                self.assertIn(page.accent_button.text().lower(), page.accent_button.styleSheet())
                page.notifications.setChecked(False)
                page.apply()
                window.notify("Test notice")
                self.assertTrue(window.notice_label.isHidden())
                self.assertFalse(db.setting("preferences")["notifications"])
                window.navigate("Songs")
                table = window.active_table
                self.assertIsNotNone(table)
                self.qt.processEvents()
                model = table.model()
                row = next(index for index in range(model.rowCount()) if model.track_at(index).id == first.id)
                other = next(index for index in range(model.rowCount()) if model.track_at(index).id == second.id)
                window.current = first
                model.set_active(first.id)
                table.set_playing(True)
                self.assertEqual(model.index(row, 0).data(), str(row + 1))
                target = table.visualRect(model.index(row, 1)).center()
                QTest.mouseMove(table.viewport(), target)
                self.qt.processEvents()
                self.assertEqual(table.hover_row, row)
                with patch.object(window, "toggle_play") as toggle, patch.object(window, "play_track") as play:
                    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton,
                                     pos=table.visualRect(model.index(row, 0)).center())
                    toggle.assert_called_once_with()
                    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton,
                                     pos=table.visualRect(model.index(other, 0)).center())
                    play.assert_called_once_with(second.id)
                QApplication.sendEvent(table.viewport(), QEvent(QEvent.Type.Leave))
                self.assertEqual(table.hover_row, -1)
            finally:
                self.close_window(window)

    def test_play_local_copy_preserves_the_failed_remote_occurrence(self):
        Gst.init(None)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "copy.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=4", str(path)], check=True)
            db = Catalog(root / "profile")
            scan(db, [path], playback, lambda *_: None, lambda: False)
            [local] = db.tracks()
            db.write("UPDATE tracks SET title='Café',artist='Test artist',album='The Album' WHERE id=?", (local.id,))
            profile = db.save_music_server(MusicServer("source", "Server", "https://music.example", "listener"))
            remote, other = db.server_tracks(profile, [
                {"id": "same", "title": "CAFE\u0301", "artist": " Test  Artist ", "album": "the album", "duration": 4},
                {"id": "other", "title": "Some other song", "artist": "Test Artist", "album": "The Album", "duration": 4},
            ])
            self.assertEqual([track.id for track in db.local_copies(remote, Event())], [local.id])
            self.assertFalse(db.local_copies(other, Event()))
            sink = Gst.ElementFactory.make("fakesink")
            sink.set_property("sync", True)
            window = Window(db, AudioEngine(sink))
            try:
                window.queue.upcoming = [other.id, remote.id]
                with patch.object(window, "start_server_track", side_effect=lambda *_: window.server_failed("Offline")):
                    window.play_track(remote.id)
                    self.assertEqual(window.failed_server_key, remote.id)
                with patch("stoctave.lookup.fetch", side_effect=lambda _host, _provider, action, **_options: action(Event())), \
                     patch("stoctave.lookup.choose", return_value=0):
                    window.play_local_copy(remote)
                self.assertTrue(window.is_playing)
                self.assertEqual(window.current.id, local.id)
                self.assertEqual(window.queue.current, remote.id)
                self.assertEqual(db.setting("session")["upcoming"], [other.id, remote.id])
                self.assertEqual(db.setting("session")["current"], remote.id)
                window.reopen_current(playing=False, offset=1000)
                self.assertEqual((window.current.id, window.queue.current), (local.id, remote.id))
                self.assertEqual(db.setting("session")["offset"], 0)
            finally:
                self.close_window(window)

    def test_explore_switch_cancels_old_search_and_routes_top_query(self):
        Gst.init(None)
        with tempfile.TemporaryDirectory() as directory:
            db = Catalog(directory)
            profile = db.save_music_server(MusicServer("hifi", "Hi-Fi", "https://music.example", "listener"))
            window = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
            try:
                window.show()
                window.server_passwords[profile] = "fixture"
                window.navigate("Explore")
                explore = window.explore_page
                audius = explore.pages["Discover"]
                received = Event()
                stopped = Event()

                def slow_search(cancel, *_args, **_fields):
                    received.set()
                    if cancel.wait(4):
                        stopped.set()
                    return [{"id": "stale", "title": "Canceled result"}]

                with patch.object(audius.client, "browse", side_effect=slow_search):
                    explore.search_online("old query")
                    self.wait_for(received.is_set)
                    self.assertTrue(audius.loading)
                    explore.source_picker.setCurrentIndex(explore.source_picker.findData(profile.id))
                    self.wait_for(stopped.is_set)
                    self.assertFalse(audius.loading)
                    self.assertIsNone(audius.model)
                server = explore.pages["Discover"]
                with patch.object(server.client, "browse", return_value=[{"id": "new", "title": "New result"}]) as browse:
                    explore.search_online("new query")
                    self.wait_for(lambda: server.model is not None)
                    self.assertEqual(browse.call_args.kwargs["query"], "new query")
                    self.assertEqual(server.model.rowCount(), 1)
                    more = next(control for control in server.findChildren(QPushButton) if control.text() == "More actions")
                    with patch.object(window, "track_menu") as menu:
                        more.click()
                        self.assertEqual(menu.call_args.args, (server.listing, server.model))
                        self.assertEqual(menu.call_args.kwargs["anchor"], more.mapToGlobal(more.rect().bottomLeft()))
            finally:
                self.close_window(window)

    def test_lyrics_wrap_and_follow_with_a_fading_active_line(self):
        line = "A long line fits the reading pane, even when it needs to wrap onto several lines of text."
        view = LyricsView([(row * 1500, line) for row in range(35)], lambda: True)
        self.addCleanup(view.close)
        view.resize(660, 210)
        view.show()
        self.qt.processEvents()
        wide_height = view.visualItemRect(view.item(0)).height()
        view.resize(210, 210)
        self.qt.processEvents()
        self.assertGreater(view.visualItemRect(view.item(0)).height(), wide_height)
        self.assertFalse(view.horizontalScrollBar().isVisible())
        view.set_active(12)
        self.wait_for(lambda: view.intensity(12) == 1 and view.verticalScrollBar().value() > 0)
        view.set_active(13)
        self.wait_for(lambda: 0 < view.intensity(13) < 1 and 0 < view.intensity(12) < 1)
        self.wait_for(lambda: view.intensity(13) == 1)
        view.hold_follow()
        view.verticalScrollBar().setValue(0)
        view.set_active(24)
        self.wait_for(lambda: view.intensity(24) == 1)
        self.assertEqual(view.verticalScrollBar().value(), 0)

    def test_spectrum_shares_a_bounded_scale_and_eases_visible_updates(self):
        self.assertEqual(spectrum_levels((-100, -100)), (0., 0.))
        peaks = spectrum_levels((-100, -12, -100))
        self.assertEqual(peaks, (.125, .75, .125))
        for mirrored in (False, True):
            widget = Spectrum("#c1adff", "#18182a", mirrored=mirrored)
            self.addCleanup(widget.close)
            widget.show()
            self.qt.processEvents()
            widget.update_levels((-100, -12, -100))
            self.wait_for(lambda: 0 < widget.display_levels[1] < peaks[1])
            self.wait_for(lambda: widget.display_levels == peaks)
            widget.hide()
            widget.update_levels((-100, -100))
            self.assertEqual(widget.display_levels, (0., 0.))

    def test_palette_legibility(self):
        for theme in THEMES:
            for accent in ("", "#112222", "#ffffff", "#cc0077", "#ffff00"):
                palette = theme_palette(theme, accent)
                for role in ("text", "dim", "accent"):
                    for surface in ("bg", "panel", "raised", "hover"):
                        self.assertGreaterEqual(contrast(palette[role], palette[surface]), 4.5)
                self.assertGreaterEqual(contrast(palette["accent"], palette["on_accent"]), 4.5)
        coral = theme_palette("Light", "#ad493e")
        teal = theme_palette("Light", "#218976")
        self.assertEqual(theme_palette("Dark")["accent"], "#c1adff")
        self.assertEqual(theme_palette("Dark")["panel"], "#1b1d2e")
        for role in ("bg", "rail", "panel", "raised", "hover", "canvas", "line", "rim", "tint", "accent"):
            self.assertNotEqual(coral[role], teal[role], role)
        self.assertGreaterEqual(contrast(coral["on_accent"], coral["accent"]), 4.5)

    def test_transport_order_and_settings_fit_across_widths_and_text_sizes(self):
        Gst.init(None)
        for scale in (85, 100, 155):
            with self.subTest(scale=scale), tempfile.TemporaryDirectory() as temp:
                db = Catalog(temp)
                db.configure("preferences", {"scale": scale, "reduce_motion": True})
                window = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
                try:
                    window.show()
                    window.resize(1760, 760)
                    self.qt.processEvents()
                    ordered = (window.previous_button, window.play_button, window.next_button, window.shuffle_button,
                               window.repeat_button, window.elapsed, window.seekbar, window.remaining, window.track_icon,
                               window.favorite, window.equalizer_button, window.output_button, window.volume_button,
                               window.fullscreen_button)
                    centers = [widget.mapTo(window, widget.rect().center()) for widget in ordered]
                    self.assertEqual([point.x() for point in centers], sorted(point.x() for point in centers))
                    self.assertLessEqual(max(point.y() for point in centers) - min(point.y() for point in centers), 1)
                    for width in (455, 520, 760, 1024, 1400):
                        window.resize(width, 520)
                        QTest.qWait(35)
                        player = window.player_view
                        for widget in (*ordered, window.volume_bar, window.volume_readout):
                            box = QRect(widget.mapTo(player, QPoint()), widget.size())
                            self.assertTrue(player.rect().contains(box), (width, widget.accessibleName(), box))
                        for group in (ordered[:8], (*ordered[8:-1], window.volume_bar,
                                                     window.volume_readout, ordered[-1])):
                            bounds = [QRect(widget.mapTo(player, QPoint()), widget.size()) for widget in group]
                            for left, right in zip(bounds, bounds[1:]):
                                self.assertLess(left.right(), right.left(), (scale, width, left, right))
                        eq, output = window.equalizer_button, window.output_button
                        self.assertTrue(eq.isVisible() and output.isVisible())
                        self.assertEqual(eq.geometry().right() + 1 + eq.parentWidget().layout().spacing(),
                                         output.geometry().left())
                    window.resize(455, 380)
                    window.equalizer_button.click()
                    self.qt.processEvents()
                    popup = window.equalizer_popup
                    self.assertTrue(popup.isVisible())
                    self.assertIsNone(window.settings_view)
                    centers = [band.mapTo(popup, band.rect().center()) for band in popup.bands]
                    self.assertTrue(all(band.orientation() == Qt.Orientation.Vertical for band in popup.bands))
                    self.assertEqual(len({point.x() for point in centers}), 10)
                    self.assertEqual(len({point.y() for point in centers}), 1)
                    self.assertTrue(all(popup.rect().contains(point) for point in centers))
                    if window.engine.supports("equalizer-10bands"):
                        popup.preset.setCurrentIndex(popup.preset.findData("Warm"))
                        equalizer = window.engine.filters["equalizer-10bands"]
                        self.assertEqual(equalizer.get_property("band0"), 3)
                        slider = popup.bands[0]
                        slider.setSliderDown(True)
                        slider.setSliderPosition(-2)
                        self.assertIs(equalizer, window.engine.filters["equalizer-10bands"])
                        self.assertEqual(equalizer.get_property("band0"), -2)
                        slider.setSliderDown(False)
                        self.assertEqual(popup.preset.currentData(), "Custom")
                        window.save_state()
                        self.assertEqual(db.setting("preferences")["dsp"]["bands"][0], -2)
                    popup.close()
                    window.preferences()
                    settings = window.settings_view
                    for index in range(settings.tabs.count()):
                        settings.tabs.setCurrentIndex(index)
                        self.qt.processEvents()
                        pane = settings.tabs.currentWidget()
                        self.assertGreater(pane.viewport().width(), 280)
                        self.assertGreater(pane.viewport().height(), 130)
                finally:
                    window.close()

    def test_timeline_line_hover_waveform_and_release_seek(self):
        motion = True
        slider = TransportSlider(theme_palette("Dark"), timeline=True, motion_enabled=lambda: motion)
        slider.resize(260, 36)
        slider.setRange(0, 40_000)
        slider.setSingleStep(5_000)
        slider.setTracking(False)
        slider.setValue(10_000)
        slider.set_peaks((.3, .9, .5, .7) * 15)
        self.assertEqual(slider.waveform_alpha, 0)

        track = slider.track()
        bounds = slider.waveform_shape(track).boundingRect()
        self.assertGreater(bounds.bottom(), track.center().y() + 10)
        self.assertLess(bounds.top(), track.center().y() - 10)
        self.assertEqual(bounds.center().y(), track.center().y())

        center = QPointF(slider.rect().center())
        enter = lambda: QApplication.sendEvent(slider, QEnterEvent(center, center, center))
        leave = lambda: QApplication.sendEvent(slider, QEvent(QEvent.Type.Leave))
        enter()
        self.assertEqual(slider.waveform_alpha, 0)
        self.wait_for(lambda: slider.waveform_alpha == 1)
        leave()
        self.wait_for(lambda: slider.waveform_alpha == 0)
        motion = False
        enter()
        self.assertEqual(slider.waveform_alpha, 1)
        leave()
        self.assertEqual(slider.waveform_alpha, 0)
        QApplication.sendEvent(slider, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason))
        self.assertEqual(slider.waveform_alpha, 1)
        QApplication.sendEvent(slider, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason))
        self.assertEqual(slider.waveform_alpha, 0)

        updates = QSignalSpy(slider.valueChanged)
        QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=QPoint(80, 18))
        QTest.mouseMove(slider, QPoint(160, 18))
        self.assertEqual(updates.count(), 0)
        QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=QPoint(190, 18))
        self.assertEqual(updates.count(), 1)
        self.assertEqual(slider.value(), slider.position_at(190))
        QTest.keyClick(slider, Qt.Key.Key_Right)
        self.assertEqual(slider.value(), slider.position_at(190) + 5_000)

    def test_focus_shortcut_repeat_states_and_live_spectrum(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "tone.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=947:duration=4",
                            str(source)], check=True)
            db = Catalog(root / "data")
            scan(db, [str(source)], playback, lambda *_: None, lambda: False)
            track = db.tracks(limit=1)[0]
            image = QImage(50, 50, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.darkCyan)
            cover = root / "cover.png"
            self.assertTrue(image.save(str(cover)))
            db.write("UPDATE tracks SET custom_artwork=? WHERE id=?", (db.cache_artwork(cover), track.id))
            db.configure("preferences", {"language": "pt-BR", "reduce_motion": True})
            sink = Gst.ElementFactory.make("fakesink")
            sink.set_property("sync", True)
            window = Window(db, AudioEngine(sink))
            try:
                window.show()
                window.activateWindow()
                window.play_track(track.id)
                self.qt.processEvents()
                self.assertEqual(window.repeat_button.toolTip(), "Repetição desativada")
                window.toggle_repeat()
                queue_icon = window.repeat_button.icon().pixmap(18).toImage()
                self.assertTrue(window.repeat_button.property("chosen"))
                window.toggle_repeat()
                self.assertEqual(window.repeat_button.toolTip(), "Repetir faixa")
                self.assertTrue(window.repeat_button.property("chosen"))
                self.assertNotEqual(window.repeat_button.icon().pixmap(18).toImage(), queue_icon)
                QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
                self.wait_for(lambda: window.mode == "Focus")
                self.assertFalse(window.canvas.backdrop.isNull())
                cached = window.canvas.backdrop.cacheKey()
                window.resize(660, 500)
                self.qt.processEvents()
                self.assertEqual(window.canvas.backdrop.cacheKey(), cached)
                if window.engine.supports("spectrum"):
                    self.wait_for(lambda: window.transport_spectrum.levels
                                  and max(window.transport_spectrum.levels) > -60)
                    self.assertFalse(window.transport_spectrum.grab().isNull())
                    window.hide()
                    window.poll_audio()
                    self.assertFalse(window.engine.filters["spectrum"].get_property("post-messages"))
                    self.assertTrue(window.is_playing)
                    window.show()
                    window.activateWindow()
                    window.poll_audio()
                    self.assertTrue(window.engine.filters["spectrum"].get_property("post-messages"))
                    window.toggle_play()
                    self.assertFalse(window.transport_spectrum.levels)
                QTest.keyClick(window, Qt.Key.Key_Escape)
                self.wait_for(lambda: window.mode == "")
                self.assertTrue(window.canvas.backdrop.isNull())
            finally:
                self.close_window(window)

    def test_wheel_steps_ease_and_pixel_scrolling_stays_native(self):
        scroll = QScrollArea()
        content = QLabel("Scroll")
        content.resize(200, 1000)
        scroll.setWidget(content)
        scroll.resize(220, 180)
        scroll.show()
        self.qt.processEvents()
        wheel = WheelScroll(scroll, lambda: True)
        view = scroll.viewport()

        def event(pixel, angle):
            return QWheelEvent(QPointF(12, 12), QPointF(12, 12), QPoint(0, pixel), QPoint(0, angle),
                               Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)

        self.assertFalse(wheel.eventFilter(view, event(-15, -120)))
        self.assertTrue(wheel.eventFilter(view, event(0, -120)))
        self.wait_for(lambda: scroll.verticalScrollBar().value() == 70)
        scroll.close()

    def test_pinned_library_targets_and_companion_inspector(self):
        Gst.init(None)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            recording = root / "Pin fixture.flac"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1",
                            "-metadata", "title=Pin fixture", "-metadata", "album=Edition",
                            "-metadata", "artist=Local Ensemble", "-metadata", "disc=2",
                            "-metadata", "track=4", str(recording)], check=True)
            db = Catalog(root / "profile")
            scan(db, [str(recording)], playback, lambda *_: None, lambda: False)
            track = db.tracks()[0]
            playlist = db.write("INSERT INTO playlists(name,rules) VALUES (?,?)",
                                ("Local rule", '[["title","contains","Pin"]]'))
            window = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
            try:
                window.resize(1100, 700)
                window.show()
                for view, detail in (("Album", ("Edition", "Local Ensemble")),
                                     ("Group", ("folder", str(root))), ("Playlist", playlist)):
                    window.navigate(view, detail)
                    pin = next(button for button in window.page.findChildren(QPushButton)
                               if button.accessibleName() == "Pin to Home")
                    pin.click()
                    self.assertEqual(pin.accessibleName(), "Unpin from Home")
                    if view == "Album":
                        table = window.active_table
                        self.assertTrue(table.isColumnHidden(3))
                        self.assertEqual(table.model().index(0, 0).data(), "2·04")
                window.navigate("Home")
                self.assertEqual([pin["title"] for pin in db.setting("pins")], ["Edition", str(root), "Local rule"])
                pinned_rule = next(button for button in window.page.findChildren(QPushButton) if button.text() == "Local rule")
                pinned_rule.click()
                self.assertEqual(window.selection, ("Playlist", playlist))
                self.assertEqual(window.active_table.model().rowCount(), 1)
                window.show_inspector("Playing")
                choice = window.inspect_visible
                window.open_track(track.id, playing=False)
                self.assertIsNotNone(window.inspector_cover)
                window.navigate("Track", track.id)
                self.assertIsNone(window.inspector_cover)
                self.assertIsNotNone(window.output_label)
                window.navigate("Home")
                self.assertEqual(window.inspect_visible, choice)
                self.assertIsNotNone(window.inspector_cover)
            finally:
                self.close_window(window)

    def test_saved_radio_restores_offline_and_failure_leaves_local_queue_playable(self):
        Gst.init(None)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            recording = root / "local.flac"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=440:duration=3",
                            str(recording)], check=True)
            db = Catalog(root / "profile")
            scan(db, [str(recording)], playback, lambda *_: None, lambda: False)
            track = db.tracks(limit=1)[0]
            station = db.station("https://example.invalid/live", "Test radio", saved=True)
            db.configure("session", {"current": station, "upcoming": [track.id]})
            sink = Gst.ElementFactory.make("fakesink")
            sink.set_property("sync", True)
            engine = AudioEngine(sink)
            with patch.object(engine, "load_stream", return_value=False) as request:
                window = Window(db, engine)
                try:
                    window.show()
                    self.assertTrue(window.current.live)
                    self.assertFalse(window.is_playing)
                    self.assertFalse(window.seekbar.isEnabled())
                    self.assertFalse(hasattr(window, "online_client"))
                    request.assert_not_called()
                    window.toggle_play()
                    self.assertEqual(window.radio_retries, 1)
                    for _ in range(2):
                        window.radio_retry_at = 0
                        window.poll_audio()
                    self.assertEqual(request.call_count, 3)
                    self.assertFalse(window.is_playing)
                    self.assertEqual(window.queue.upcoming, [track.id])
                    window.next()
                    self.wait_for(lambda: window.current.id == track.id and window.position > 100)
                    self.assertTrue(window.seekbar.isEnabled())
                finally:
                    self.close_window(window)

    def test_selecting_a_song_preserves_existing_queue_without_adding_its_folder(self):
        Gst.init(None)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "album"
            folder.mkdir()
            source = folder / "Alpha.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=6", str(source)], check=True)
            for name in ("Bravo", "Charlie"):
                shutil.copyfile(source, folder / f"{name}.wav")
            db = Catalog(Path(temp) / "profile")
            scan(db, [str(folder)], playback, lambda *_: None, lambda: False)
            a, b, c = (track.id for track in db.tracks())
            sink = Gst.ElementFactory.make("fakesink")
            sink.set_property("sync", True)
            window = Window(db, AudioEngine(sink))
            try:
                window.show()
                window.navigate("Group", ("folder", str(folder)))
                table = window.active_table
                table.activated.emit(table.model().index(0, 1))
                self.assertEqual(window.current.id, a)
                self.assertEqual(window.queue.upcoming, [])
                self.assertIsNone(window.prepared_key)
                play_all = next(button for button in window.page.findChildren(QPushButton)
                                if button.accessibleName() == "Play all")
                play_all.click()
                self.assertEqual(window.queue.upcoming, [b, c])
                window.clear_queue()
                window.enqueue([c])
                table.activated.emit(table.model().index(1, 1))
                self.assertEqual(window.current.id, b)
                self.assertEqual(window.queue.upcoming, [c])
                self.assertEqual(window.prepared_key, c)
                window.next()
                self.assertEqual(window.current.id, c)
            finally:
                self.close_window(window)

    @unittest.skipUnless(os.environ.get("STOCTAVE_TEST_POINTER") == "1", "requires a native X11 display")
    def test_native_pointer_drag_from_library_and_playlist_and_queue_boundary(self):
        Gst.init(None)
        with tempfile.TemporaryDirectory() as temp:
            database = Catalog(temp)
            entries = []
            for title in ("Alpha", "Bravo", "Charlie"):
                entries.append(database.write(
                    """INSERT INTO tracks(path,mtime,size,title,artist,album,album_artist,genre,year,
                       disc,number,duration,codec,rate,depth,channels,bitrate,artwork,added)
                       VALUES (?,1,1,?,'','','','','',0,0,3000,'FLAC',48000,16,2,0,'',1)""",
                    (str(Path(temp) / title), title)))
            a, b, c = entries
            playlist = database.write("INSERT INTO playlists(name) VALUES ('Drag source')")
            database.playlist_add(playlist, [b, c])
            window = Window(database, AudioEngine(Gst.ElementFactory.make("fakesink")))

            def queue_widget():
                return window.inspector.findChildren(QueueList)[-1]

            def drag(origin, target):
                command = ["xdotool", "mousemove", str(origin.x()), str(origin.y()), "mousedown", "1",
                           "sleep", ".12", "mousemove", str(origin.x() + 28), str(origin.y() + 10),
                           "sleep", ".25", "mousemove", str(target.x()), str(target.y()),
                           "sleep", ".18", "mousemove", str(target.x()), str(target.y() + 4),
                           "sleep", ".18", "mouseup", "1"]
                with subprocess.Popen(command) as pointer:
                    self.wait_for(lambda: pointer.poll() is not None)
                    self.assertEqual(pointer.returncode, 0)

            try:
                window.resize(1280, 700)
                window.show()
                window.show_inspector("Queue")
                for view, detail, expected in (("Songs", None, [a]), ("Playlist", playlist, [a, b])):
                    window.navigate(view, detail)
                    self.qt.processEvents()
                    table = window.active_table
                    row = table.visualRect(table.model().index(0, 1)).center()
                    pane = queue_widget().viewport()
                    drag(table.viewport().mapToGlobal(row), pane.mapToGlobal(pane.rect().center()))
                    self.wait_for(lambda: window.queue.upcoming == expected,
                                  diagnostic=lambda: f"Queue after drag: {window.queue.upcoming}")
                window.queue.upcoming = [a] * 98 + [b, c, a, a]
                window.queue_edited()
                queue = queue_widget()
                queue.setCurrentRow(98)
                queue.item(99).setSelected(True)
                QTest.keyClick(queue, Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
                self.assertEqual(window.queue_selection, [99, 100])
                QTest.keyClick(queue_widget(), Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
                self.assertEqual(window.queue.upcoming[100:], [b, c])
                self.assertEqual(queue_widget().selection_rows(), [0, 1])

                one, two = [database.station(f"https://example.invalid/{n}", n, saved=True) for n in ("A", "B")]
                window.navigate("Explore")
                window.explore_page.switch("Radio")
                self.qt.processEvents()
                radio = window.explore_page.pages["Radio"]
                table = radio.listing
                window.explore_page.ensureWidgetVisible(table)
                self.qt.processEvents()
                points = [table.viewport().mapToGlobal(table.visualRect(table.model().index(i, 1)).center())
                          for i in (0, 1)]
                drag(*points)
                self.wait_for(lambda: [t.id for t in radio.tracks] == [two, one])
            finally:
                self.close_window(window)

    @unittest.skipUnless(os.environ.get("STOCTAVE_TEST_MPRIS") == "1", "requires a D-Bus session")
    def test_mpris_controls_a_running_player_through_dbus(self):
        from stoctave.mpris import OBJECT, PLAYER, PROPERTIES

        Gst.init(None)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            filename = root / "MPRIS fixture.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=6", str(filename)], check=True)
            engine = AudioEngine(Gst.ElementFactory.make("fakesink"))
            engine.sink.set_property("sync", True)
            window = Window(Catalog(root / "profile"), engine)
            window.show()
            name = window.mpris.name

            def call(method, *args, ok=True):
                cmd = ["gdbus", "call", "--session", "--timeout", "3", "--dest", name,
                       "--object-path", OBJECT, "--method", method, *args]
                with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as client:
                    self.wait_for(lambda: client.poll() is not None, timeout=5)
                    out, error = client.communicate()
                    self.assertEqual(client.returncode == 0, ok, error)
                    return out

            try:
                self.wait_for(window.mpris.ready.is_set)
                self.assertIn("Stopped", call(f"{PROPERTIES}.Get", PLAYER, "PlaybackStatus"))
                call(f"{PLAYER}.OpenUri", "https://example.invalid/song", ok=False)
                call(f"{PLAYER}.OpenUri", filename.as_uri())
                self.wait_for(lambda: window.current and window.is_playing)
                self.assertIn("MPRIS fixture", call(f"{PROPERTIES}.Get", PLAYER, "Metadata"))
                call(f"{PLAYER}.Pause")
                self.wait_for(lambda: not window.is_playing)
                self.assertIn("Paused", call(f"{PROPERTIES}.Get", PLAYER, "PlaybackStatus"))
                call(f"{PROPERTIES}.Set", PLAYER, "Volume", "<0.3>")
                self.wait_for(lambda: window.volume == 30)
                self.assertAlmostEqual(window.engine.pipeline.get_property("volume"), .3, places=6)
                call(f"{PLAYER}.Seek", "1000000")
                self.wait_for(lambda: window.position >= 900)
                call(f"{PLAYER}.Play")
                self.wait_for(lambda: window.is_playing)
            finally:
                self.close_window(window)

    def test_play_file_and_edit_queue_with_duplicate_and_offline_occurrences(self):
        Gst.init(None)
        with tempfile.TemporaryDirectory() as temp, ExitStack() as cleanup:
            root = Path(temp)
            filenames = [root / f"fixture-{n}.flac" for n in range(3)]
            for n, path in enumerate(filenames):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                f"sine=frequency={220 + 100*n}:sample_rate=48000:duration=5", str(path)], check=True)
            database = Catalog(root / "state")

            def start_window():
                sink = Gst.ElementFactory.make("fakesink")
                sink.set_property("sync", True)
                window = Window(database, AudioEngine(sink))
                cleanup.callback(self.close_window, window)
                window.resize(1100, 680)
                window.show()
                return window

            first = start_window()
            first.play_file(filenames[0])
            self.wait_for(lambda: first.current and first.is_playing and first.position >= 100)
            self.assertEqual(Path(first.current.path), filenames[0])
            self.assertEqual(database.tracks(count=True), 1)
            self.assertEqual(database.query("SELECT path FROM roots"), [])
            first.toggle_play()
            first.seek(1000)
            self.wait_for(lambda: abs(first.position - 1000) < 100)
            first.import_paths([str(path) for path in filenames[1:]])
            self.wait_for(lambda: first.scan_thread is None and len(database.tracks()) == 3)
            a, b, c = (database.file_track_ids(str(path))[0] for path in filenames)
            database.write("UPDATE tracks SET missing=? WHERE id=?", (OFFLINE, b))
            first.show_inspector("Queue")
            first.insert_in_queue([b, a, c, a], 0)
            self.assertEqual(first.prepared_key, a)

            def view():
                return first.inspector.findChildren(QueueList)[-1]

            self.assertIn("Location unavailable", view().item(0).text())
            _cover, title, credit = view().item(0).data(QUEUE_DISPLAY)
            self.assertTrue(title)
            self.assertIn("Location unavailable", credit)
            view().setCurrentRow(0)
            self.wait_for(lambda: any(child.isVisible() and child.text() == "Retry availability"
                                      for child in first.inspector.findChildren(QPushButton)))
            view().clearSelection()
            for row in (1, 3):
                view().item(row).setSelected(True)
            QTest.keyClick(view(), Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
            self.assertEqual(first.queue.upcoming, [a, b, a, c])
            self.assertEqual(view().selection_rows(), [0, 2])
            QTest.keyClick(view(), Qt.Key.Key_Delete)
            self.assertEqual(first.queue.upcoming, [b, c])
            self.assertEqual(first.prepared_key, c)
            QTest.keyClick(view(), Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(first.queue.upcoming, [a, b, a, c])
            self.assertEqual(view().selection_rows(), [0, 2])
            view().rows_dropped.emit(4)
            self.assertEqual(first.queue.upcoming, [b, c, a, a])
            self.assertEqual(first.prepared_key, c)
            first.clear_queue()
            first.undo_queue()
            with patch("stoctave.app.QInputDialog.getText", return_value=("Queue snapshot", True)):
                first.save_queue_as_playlist()
            playlist, = database.query("SELECT id FROM playlists WHERE name='Queue snapshot'")
            self.assertEqual([row[1] for row in database.playlist_items(playlist[0])], [a, b, c, a, a])
            model = first.active_table.model()
            self.assertEqual(model.rowCount(), 5)
            self.assertIn("Location unavailable", model.index(1, 1).data())
            self.assertEqual(first.current.id, a)
            self.assertFalse(first.is_playing)
            self.assertLess(abs(first.position - 1000), 100)
            first.close()
            self.wait_for(lambda: first.closed)

            restored = start_window()
            self.wait_for(lambda: restored.current and restored.current.id == a)
            self.assertEqual(restored.queue.upcoming, [b, c, a, a])
            self.assertFalse(restored.is_playing)
            self.assertLess(abs(restored.position - 1000), 100)
            restored.next()
            self.assertEqual(restored.current.id, c)
            self.assertEqual(restored.queue.upcoming, [b, a, a])
            restored.play_collection([b, a, c], skip_unavailable_head=True)
            self.assertEqual(restored.current.id, a)
            self.assertEqual(restored.queue.upcoming, [b, c])

    def test_settings_integrates_tabs_localization_and_preview(self):
        with tempfile.TemporaryDirectory() as temp:
            Gst.init(None)
            window = Window(Catalog(temp), AudioEngine(Gst.ElementFactory.make("fakesink")))
            try:
                window.resize(960, 680)
                window.show()
                old_icon = window.windowIcon().cacheKey()
                window.navigate("Songs")
                window.navigate("Home")
                self.wait_for(lambda: window.page.graphicsEffect() is None)
                window.preferences()
                settings = window.settings_view
                self.assertIs(window.display_stack.currentWidget(), settings)
                self.assertFalse(window.player_view.isVisible())
                self.assertEqual([settings.tabs.tabText(i) for i in range(settings.tabs.count())],
                                 ["Appearance", "Audio", "Library", "Desktop", "Shortcuts", "About"])
                settings.tabs.setCurrentIndex(settings.about_tab)
                self.assertGreaterEqual(settings.release_choice.count(), 4)
                self.assertTrue(settings.release_notes.toPlainText())
                self.assertFalse(settings.auto_update.isChecked())
                settings.tabs.setCurrentIndex(0)
                settings.theme.showPopup()
                options = settings.theme.view()
                self.qt.processEvents()
                self.assertTrue(options.isVisible())
                popup = options.window()
                self.assertTrue(popup.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                self.assertEqual(options.geometry(), popup.rect())
                self.assertEqual(popup.grab().toImage().pixelColor(0, 0).alpha(), 0)
                light = options.model().index(settings.theme.findData("Light"), 0)
                QTest.mouseClick(options.viewport(), Qt.MouseButton.LeftButton, pos=options.visualRect(light).center())
                self.assertEqual(settings.theme.currentData(), "Light")
                settings.choose_accent("#c2633d")
                self.assertEqual(settings.surfaces[0].tint.name(), "#c2633d")
                self.assertNotEqual(window.colors()["tint"], "#c2633d")
                window.leave_preferences()
                self.assertEqual(window.settings.get("accent", ""), "")
                window.preferences()
                settings = window.settings_view
                settings.theme.setCurrentIndex(settings.theme.findData("Light"))
                settings.choose_accent("#ad493e")
                settings.language.setCurrentIndex(settings.language.findData("pt-BR"))
                settings.queue_covers.setChecked(False)
                with patch.object(window.engine, "configure_dsp", wraps=window.engine.configure_dsp) as dsp:
                    settings.apply()
                    dsp.assert_not_called()
                self.assertEqual(window.colors()["tint"], "#ad493e")
                self.assertFalse(window.settings["queue_covers"])
                self.assertNotEqual(window.windowIcon().cacheKey(), old_icon)
                self.assertEqual(window.search.placeholderText(), "Buscar na biblioteca")
                buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
                self.assertEqual(buttons.button(QDialogButtonBox.StandardButton.Cancel).text(), "Cancelar")
                self.assertEqual(window.play_button.accessibleName(), "Reproduzir")
                window.navigate("Songs")
                model = window.active_table.model() if window.active_table else None
                if model:
                    self.assertEqual(model.headerData(1, Qt.Orientation.Horizontal), "TÍTULO")
                window.resize(490, 560)
                self.qt.processEvents()
                volume = window.volume_controls
                levels = [item.mapTo(volume, item.rect().center()).y()
                          for item in (window.volume_button, window.volume_bar, window.volume_readout)]
                self.assertLessEqual(max(levels) - min(levels), 1)
                self.assertEqual(window.elapsed.width(), window.remaining.width())
                window.preferences()
                self.assertEqual(window.settings_view.tabs.tabText(0), "Aparência")
                QTest.keyClick(window.settings_view, Qt.Key.Key_Escape)
                self.assertIsNone(window.settings_view)
            finally:
                window.close()

    def test_optional_close_to_tray_keeps_session_and_quit_closes(self):
        with tempfile.TemporaryDirectory() as temp:
            Gst.init(None)
            window = Window(Catalog(temp), AudioEngine(Gst.ElementFactory.make("fakesink")))
            window.settings["close_to_tray"] = True
            window.tray = Mock()
            window.tray.isVisible.return_value = True
            with patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True):
                window.show()
                window.close()
                self.assertFalse(window.isVisible())
                self.assertFalse(window.closed)
                window.restore_from_tray()
                self.assertTrue(window.isVisible())
                window.quit_player()
                self.assertTrue(window.closed)

    def test_album_grid_reflows_without_rebuilding_the_screen(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Catalog(temp)
            for i in range(12):
                db.write("""INSERT INTO tracks
                    (path,mtime,size,title,artist,album,album_artist,genre,year,disc,number,duration,codec,rate,depth,channels,bitrate,artwork,added)
                    VALUES (?,1,1,'Title','Artist',?,'Artist','','',1,1,1000,'FLAC',48000,16,2,0,'',1)""",
                         (str(Path(temp, f"{i}.flac")), f"Album {i}"))
            Gst.init(None)
            window = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
            try:
                window.resize(1440, 900)
                window.show()
                window.navigate("Albums")
                grid = window.active_scroll.widget().findChild(AlbumGrid)
                self.assertEqual(grid.preferred, 180)
                self.wait_for(lambda: grid.columns >= 4)
                wide = grid.columns
                window.resize(480, 840)
                self.wait_for(lambda: grid.columns < wide)
                self.assertTrue(all(tile.height() > cover.height() and cover.width() == cover.height()
                                    for tile, cover in grid.tiles))
                self.assertTrue(window.player_more.isVisible())
                self.assertTrue(window.volume_bar.isVisible())
                self.assertTrue(window.fullscreen_button.isVisible())
                QTest.qWait(45)
                grid_toggle = next(item for item in window.page.findChildren(QPushButton)
                                   if item.accessibleName() == "List view")
                point = grid_toggle.mapTo(window, QPoint())
                self.assertFalse(grid_toggle.icon().isNull())
                QTest.mouseClick(grid_toggle, Qt.MouseButton.LeftButton)
                QTest.qWait(25)
                list_toggle = next(item for item in window.page.findChildren(QPushButton)
                                   if item.isVisible() and item.accessibleName() == "Artwork view")
                self.assertEqual(list_toggle.mapTo(window, QPoint()), point)
                self.assertFalse(list_toggle.icon().isNull())
                list_toggle.setFocus(Qt.FocusReason.TabFocusReason)
                self.assertTrue(list_toggle.property("keyboardFocus"))
                QTest.mouseClick(list_toggle, Qt.MouseButton.LeftButton)
                self.assertFalse(list_toggle.property("keyboardFocus"))
                self.wait_for(lambda: any(item.isVisible() for item in window.page.findChildren(AlbumGrid)))
                grid = next(item for item in window.page.findChildren(AlbumGrid) if item.isVisible())
                window.show_inspector("Queue")
                self.assertTrue(window.inspector.isVisible())
                self.assertFalse(window.center.isVisible())
                window.toggle_inspector()
                self.wait_for(grid.isVisible)
                window.toggle_sidebar()
                self.assertTrue(window.close_navigation.isVisible())
                self.assertFalse(window.center.isVisible())
                window.navigate("Home")
                self.assertTrue(window.center.isVisible())
                self.assertFalse(window.rail.isVisible())
            finally:
                window.close()

    def test_window_controls_and_fullscreen_restore(self):
        class FramelessWindow(Window):
            custom_chrome = True

        with tempfile.TemporaryDirectory() as temp:
            Gst.init(None)
            window = FramelessWindow(Catalog(temp), AudioEngine(Gst.ElementFactory.make("fakesink")))
            try:
                window.show()
                self.assertTrue(window.windowFlags() & Qt.WindowType.FramelessWindowHint)
                self.assertTrue(window.chrome.close_button.isVisible())
                self.assertTrue(all(grip.isVisible() for grip in window.chrome.grips))
                QTest.mouseClick(window.chrome.minimize, Qt.MouseButton.LeftButton)
                self.assertTrue(window.isMinimized())
                window.showNormal()
                QTest.mouseClick(window.chrome.maximize, Qt.MouseButton.LeftButton)
                self.assertTrue(window.isMaximized())
                self.assertEqual(window.chrome.maximize.accessibleName(), "Restore window")
                self.assertTrue(all(not grip.isVisible() for grip in window.chrome.grips))
                QTest.mouseClick(window.fullscreen_button, Qt.MouseButton.LeftButton)
                self.assertTrue(window.isFullScreen())
                self.assertFalse(window.chrome.isVisible())
                self.assertTrue(window.fullscreen_button.isVisible())
                QTest.mouseClick(window.fullscreen_button, Qt.MouseButton.LeftButton)
                self.assertTrue(window.isMaximized())
                QTest.mouseDClick(window.chrome, Qt.MouseButton.LeftButton, pos=QPoint(40, 15))
                self.assertFalse(window.isMaximized())
                self.assertTrue(all(grip.isVisible() for grip in window.chrome.grips))
                window.set_mode("Mini player")
                self.wait_for(window.mode_container.isVisible)
                self.assertFalse(window.split.isVisible())
                self.assertTrue(window.play_button.isVisible())
                window.set_mode("")
                self.assertTrue(window.split.isVisible())
                QTest.mouseClick(window.chrome.close_button, Qt.MouseButton.LeftButton)
                self.assertTrue(window.closed)
            finally:
                window.close()

    def test_import_search_play_queue_and_restore(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as cleanup:
            root = Path(temp)
            for title, tone in (("Arctic Light", 200), ("Blue Current", 320)):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                f"sine=frequency={tone}:sample_rate=48000:duration=5",
                                "-metadata", f"title={title}", "-metadata", "artist=Test ensemble",
                                str(root / f"{title}.flac")], check=True)
            database = Catalog(root / "state")
            Gst.init(None)

            def make_window():
                sink = Gst.ElementFactory.make("fakesink")
                sink.set_property("sync", True)
                window = Window(database, AudioEngine(sink))
                window.show()
                cleanup.callback(self.close_window, window)
                return window

            first = make_window()
            self.assertEqual(QFontInfo(first.song_title.font()).family(), "Geist")
            self.assertEqual(QFontInfo(first.elapsed.font()).family(), "Geist Mono")
            mark = first.findChild(QLabel, "wordmark")
            self.assertEqual(QFontInfo(mark.font()).family(), "Geist")
            self.assertEqual(mark.text(), "Stoctave")
            self.assertGreaterEqual(mark.font().weight(), QFont.Weight.Bold)
            self.assertLessEqual(QFontMetrics(mark.fitted_font()).horizontalAdvance(mark.text()), mark.width())
            first.import_paths([str(root)])
            self.wait_for(lambda: first.scan_thread is None and len(database.tracks()) == 2,
                          diagnostic=lambda: f"Import status: {first.notice}. {first.notice_label.toolTip()}")
            first.search.setText("curr")
            self.wait_for(lambda: first.active_table is not None and first.selection == ("Search", "curr"))
            row = first.active_table.model().index(0, 1)
            first.active_table.selectRow(0)
            first.active_table.setCurrentIndex(row)
            QTest.keyClick(first.active_table, Qt.Key.Key_Return)
            self.wait_for(lambda: first.current is not None and first.position >= 150)
            self.assertEqual(first.current.title, "Blue Current")
            self.wait_for(lambda: any(first.seekbar.peaks))
            first.toggle_play()
            slider = first.seekbar
            changes = QSignalSpy(slider.valueChanged)
            before_seek = first.position
            start = QPoint(round(slider.width() * .45), slider.height() // 2)
            end = QPoint(round(slider.width() * .72), slider.height() // 2)
            QTest.mousePress(slider, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(slider, end)
            self.assertEqual(changes.count(), 0)
            self.assertEqual(first.position, before_seek)
            QTest.mouseRelease(slider, Qt.MouseButton.LeftButton, pos=end)
            self.assertEqual(changes.count(), 1)
            self.wait_for(lambda: abs(first.position - slider.position_at(end.x())) < 100)
            first.toggle_play()
            processor = first.processing_label
            first.volume_bar.setSliderDown(True)
            first.volume_bar.setSliderPosition(42)
            self.assertAlmostEqual(first.engine.pipeline.get_property("volume"), .42)
            self.assertIs(first.processing_label, processor)
            self.assertEqual(first.volume_readout.text(), "42%")
            first.toggle_mute()
            self.assertTrue(first.engine.pipeline.get_property("mute"))
            first.volume_bar.setSliderDown(False)
            first.volume_bar.setValue(0)
            first.toggle_mute()
            self.assertEqual(first.volume, 42)
            self.assertFalse(first.engine.pipeline.get_property("mute"))
            track_id = first.current.id
            QTest.mouseClick(first.song_title, Qt.MouseButton.LeftButton)
            self.assertEqual(first.selection, ("Track", track_id))
            first.go(-1)
            self.assertTrue(first.active_table is not None)
            first.settings["reduce_motion"] = True
            first.navigate("Home")
            self.assertIsNone(first.page.graphicsEffect())
            first.go(-1)
            other = database.tracks(search="arct")[0]
            first.enqueue([other.id], next_up=True)
            first.show_inspector("Queue")
            self.assertEqual(first.queue.peek(), other.id)
            key = database.write("INSERT INTO playlists(name) VALUES (?)", ("Local selection",))
            first.add_to_playlist(key, [track_id, other.id])
            first.toggle_favorite(track_id)
            self.assertEqual(database.track(track_id).favorite, 1)
            QTest.mouseClick(first.play_button, Qt.MouseButton.LeftButton)
            self.assertFalse(first.is_playing)
            first.seekbar.setValue(1500)
            self.wait_for(lambda: 1350 <= first.position <= 1650)
            first.next()
            self.wait_for(lambda: first.current.id == other.id and first.position >= 150)
            self.wait_for(lambda: first.seekbar.peaks is first.waveforms.peaks and any(first.seekbar.peaks))
            first.toggle_play()
            first.seekbar.setValue(1900)
            self.wait_for(lambda: 1750 <= first.position <= 2050)
            self.close_window(first)

            second = make_window()
            self.assertEqual(second.current.id, other.id)
            self.assertFalse(second.is_playing)
            self.wait_for(lambda: 1750 <= second.position <= 2050 and second.engine.pending_seek is None)
            second.navigate("Playlist", key)
            self.assertEqual(second.active_table.model().rowCount(), 2)
            self.close_window(second)

    def test_cue_queue_and_software_output_recovery(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as cleanup:
            root = Path(temp)
            audio = root / "Album.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=6", str(audio)], check=True)
            cue = root / "Album.cue"
            cue.write_text('TITLE "Queue album"\nFILE "Album.wav" WAVE\n'
                           'TRACK 01 AUDIO\nTITLE "First"\nINDEX 01 00:00:00\n'
                           'TRACK 02 AUDIO\nTITLE "Second"\nINDEX 01 00:02:00\n'
                           'TRACK 03 AUDIO\nTITLE "Third"\nINDEX 01 00:04:00\n', encoding="utf-8")
            database = Catalog(root / "state")
            self.assertEqual(scan(database, [str(cue)], playback, lambda *_: None, lambda: False)[2:], (0, []))
            first, second, third = database.file_track_ids(str(cue))

            def new_sink():
                sink = Gst.ElementFactory.make("fakesink")
                sink.set_property("sync", True)
                return sink

            def new_window():
                window = Window(database, AudioEngine(new_sink()))
                cleanup.callback(self.close_window, window)
                window.show()
                return window

            before = new_window()
            before.play_collection([first, second, third])
            self.wait_for(lambda: before.position > 150)
            before.toggle_play()
            before.seek(1750)
            self.wait_for(lambda: 1650 <= before.position <= 1850)
            self.assertFalse(before.is_playing)
            with patch.object(before.engine, "continue_segment", wraps=before.engine.continue_segment) as advance:
                before.toggle_play()
                self.wait_for(lambda: before.current.id == second and before.position > 120)
                advance.assert_called_once_with(2 * Gst.SECOND, 4 * Gst.SECOND)
            before.next()
            self.wait_for(lambda: before.current.id == third and before.position > 120)
            before.toggle_play()
            before.seek(850)
            self.wait_for(lambda: 750 <= before.position <= 950)
            before.close()
            self.wait_for(lambda: before.closed)

            after = new_window()
            self.assertEqual(after.current.id, third)
            self.assertFalse(after.is_playing)
            self.wait_for(lambda: 750 <= after.position <= 950 and after.engine.pending_seek is None)
            device = Mock()
            device.create_element.return_value = new_sink()
            with patch.object(after.engine, "devices", return_value={"external": ("Test endpoint", device)}):
                after.change_device("external")
            self.wait_for(lambda: after.engine.pending_seek is None)
            after.toggle_play()
            self.wait_for(lambda: after.position >= 950)
            offset = after.position
            with patch.object(after.engine, "poll", return_value=[("device-removed", "external")]):
                after.poll_audio()
            self.assertEqual(after.settings["device"], "external")
            self.assertEqual(after.engine.device, "")
            self.assertEqual(after.current.id, third)
            self.wait_for(lambda: after.position > offset and after.engine.pending_seek is None)
            self.assertTrue(after.is_playing)
            after.seek(350)
            with patch.object(after.engine, "devices", return_value={"external": ("Test endpoint", device)}):
                after.change_device("external")
            self.wait_for(lambda: after.engine.pending_seek is None)
            error = playback.GLib.Error.new_literal(Gst.ResourceError.quark(), "Endpoint write failed", Gst.ResourceError.WRITE)
            after.engine.bus.post(Gst.Message.new_error(after.engine.sink, error, "virtual endpoint test"))
            self.wait_for(lambda: after.engine.device == "" and after.position > 400)
            self.assertEqual(after.settings["device"], "external")
