"""End-to-end queue, privacy and recovery checks runnable in the portable runtime."""
from contextlib import closing
from io import BytesIO
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
import wave

from PySide6.QtWidgets import QApplication
from stoctave import connectivity, playback
from stoctave.app import Window
from stoctave.library import Catalog, MusicServer, scan
from stoctave.listenbrainz import CAPACITY, ListenBrainz, deliver, queue_listen
from stoctave.navidrome import Subsonic, UnsupportedBrowse
from stoctave.online import LookupError, OnlineClient
from stoctave.playback import AudioEngine, Gst, PlayQueue
from stoctave.queue_model import BACK_LIMIT
from stoctave.radio import stream_candidates
from stoctave.updates import published_releases

PROFILE = MusicServer("test", "Private host", "https://private.invalid", "private-account")


class OrderTests(unittest.TestCase):
    def test_every_sequence_through_shuffle_and_json(self):
        for keys in product(range(1, 5), repeat=4):
            q = PlayQueue()
            q.start([9, *keys])
            q.shuffle(True)
            self.assertCountEqual(q.upcoming, keys)
            q = PlayQueue(json.loads(json.dumps(q.dump())))
            q.shuffle(False)
            self.assertEqual(q.upcoming, list(keys))

    def test_refill_and_preload_share_one_permutation(self):
        q = PlayQueue()
        q.start([1, 2, 1, 3])
        q.repeat = 1
        with patch("stoctave.queue_model.random.shuffle", side_effect=lambda items: items.reverse()) as shuffle:
            q.shuffle(True)
            self.assertEqual([q.advance() for _ in range(3)], [3, 1, 2])
            for _ in range(4):
                self.assertEqual(q.peek(), q.peek())
                self.assertEqual([q.advance() for _ in range(4)], [3, 1, 2, 1])
            self.assertEqual(shuffle.call_count, 5)
            q.repeat = 2
            self.assertEqual(q.advance(), 1)
            self.assertIsNone(q.advance(automatic=False))
            q.start([7])
            q.repeat = 1
            for _ in range(10000):
                q.advance()
            self.assertEqual(len(q.previous), BACK_LIMIT)
            self.assertEqual(q.back(), 7)
            self.assertEqual(len(q.dump()["previous"]), BACK_LIMIT - 1)

    def test_insert_edit_remove_and_back(self):
        q = PlayQueue({"current": 1, "upcoming": [2, 3, 2], "previous": list(range(10000))})
        self.assertEqual(len(q.previous), BACK_LIMIT)
        q.insert(0, [4, 4], priority=True)
        with patch("stoctave.queue_model.random.shuffle", side_effect=lambda items: items.reverse()):
            q.shuffle(True)
            q.remove({2})
            q.insert(0, [5], priority=True)
            q.reorder([3], 5)
            q = PlayQueue(q.dump())
            q.shuffle(False)
        self.assertEqual(q.upcoming, [5, 4, 4, 2, 3])
        self.assertEqual(q.advance(), 5)
        self.assertEqual(q.back(), 1)
        self.assertEqual(q.advance(), 5)


class PlayerChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        Gst.init(None)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(connectivity.set_offline, False)
        self.root = Path(temp.name).resolve()
        self.db = Catalog(self.root / "profile")
        self.db.save_music_server(PROFILE)
        self.remote, = self.db.server_tracks(PROFILE, [
            {"id": "x", "title": "Test", "artist": "Sample", "duration": 70}])

    def locals(self):
        paths = []
        for index in range(4):
            paths.append(self.root / f"{index}.wav")
            with wave.open(str(paths[-1]), "wb") as f:
                f.setparams((1, 2, 44100, 0, "NONE", ""))
                f.writeframes(bytes(44100 * 8))
        result = scan(self.db, paths, playback, lambda *_: None, lambda: False)
        self.assertEqual(result[:3], (4, 0, 0), result)
        files = {Path(track.path).name: track.id for track in self.db.tracks() if not track.streamed}
        self.assertEqual(set(files), {path.name for path in paths})
        return [files[path.name] for path in paths]

    def window(self):
        sink = Gst.ElementFactory.make("fakesink")
        sink.set_property("sync", True)
        w = Window(self.db, AudioEngine(sink))
        w.show()
        self.app.processEvents()
        return w

    def test_station_editor_and_order_survive_refresh_and_restart(self):
        from stoctave.explore import RadioPage
        from PySide6.QtCore import Qt
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        import sqlite3

        key = self.db.station("https://one.example/live", "Station", saved=True, directory_id="entry")
        other = self.db.station("https://two.example/live", "Other", saved=True)
        self.db.write("INSERT INTO radio_bookmarks(station,title,artist,heard_at) VALUES(?,?,?,?)",
                      (-key, "Saved song", "Artist", 123))
        self.db.edit_station(key, " My  radio ", "https://one.example/live", "https://one.example/backup", True)
        self.assertEqual(self.db.station_links(key), ("entry", "https://one.example/backup"))
        self.assertEqual(self.db.station("https://one.example/new", "Broadcast", directory_id="entry"), key)
        self.assertEqual(self.db.stations()[0].title, "My radio")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.edit_station(key, "Duplicate", "https://two.example/live", "", False)
        self.assertEqual(self.db.track(key).title, "My radio")
        self.db.edit_station(key, "Custom", "https://manual.example/audio", "", False)
        self.assertEqual(self.db.station_links(key), ("", ""))
        window = self.window()
        try:
            page = RadioPage(window)
            page.listing.selectRow(1)
            moved = page.tracks[1].id
            self.app.sendEvent(page.listing, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier))
            self.assertEqual(page.listing.currentIndex().row(), 0)
            self.assertEqual(page.tracks[0].id, moved)
            db = Catalog(self.root / "profile")
            self.assertEqual([t.id for t in db.stations()], [other, key])
            self.assertEqual(db.query("SELECT station FROM radio_bookmarks"), [(-key,)])
            page.keys = [key]
            page.refresh_local()
            self.assertIsNone(page.listing.reorder_station)
            page.saved()
            self.assertEqual([t.id for t in page.tracks], [other, key])
        finally:
            window.quit_player()

    def test_station_moves_reuse_table_and_bound_writes(self):
        from stoctave.explore import RadioPage
        from stoctave.library import PAGE
        with closing(self.db.connect()) as db, db:
            db.executemany("INSERT INTO radio_stations(url,name,saved) VALUES(?,?,1)",
                           ((f"https://test.invalid/{i}", f"{i:04}") for i in range(PAGE * 3)))
        window = self.window()
        try:
            page = RadioPage(window)
            table = page.listing
            table.selectRow(0)
            first = page.tracks[0].id
            page.move_station(0, PAGE - 1)
            self.assertIs(page.listing, table)
            self.assertEqual(table.currentIndex().row(), PAGE - 1)
            self.assertEqual(page.model.track_at(PAGE - 1).id, first)
            other = page.model.track_at(PAGE).id
            statements = []
            connect = self.db.connect

            def traced():
                connection = connect()
                connection.set_trace_callback(statements.append)
                return connection

            with patch.object(self.db, "connect", traced):
                page.move_station(PAGE - 1, 0)
                self.assertFalse(statements)
                page.move_station(PAGE - 1, 1)
            self.assertEqual(sum(s.startswith("UPDATE radio_stations") for s in statements), 2)
            self.assertEqual(page.model.track_at(PAGE - 1).id, other)
            self.assertEqual(page.model.track_at(PAGE).id, first)
            self.assertEqual(table.currentIndex().row(), PAGE)
            for _ in range(4):
                page.move_station(PAGE, -1)
                page.move_station(PAGE - 1, 1)
            self.db.write("UPDATE radio_stations SET favorite=1 WHERE id=?", (-page.tracks[0].id,))
            page.refresh_local()
            page.move_station(PAGE, -PAGE)
            self.assertTrue(page.tracks[0].favorite)
            self.assertEqual(page.tracks[0].id, first)
            self.assertEqual(Catalog(self.db.directory).stations(), page.tracks)
            self.db.write("""CREATE TRIGGER fail_move BEFORE UPDATE OF station_order ON radio_stations
                          BEGIN SELECT RAISE(ABORT, 'rollback'); END""")
            with patch.object(window, "notify") as notify:
                page.move_station(0, 2)
                notify.assert_called_once()
            self.assertEqual(self.db.stations(), page.tracks)
        finally:
            window.quit_player()

    def test_queue_moves_keep_view_preload_and_flush_on_exit(self):
        from stoctave.ui import QueueList
        a, b, c, d = self.locals()
        w = self.window()
        try:
            w.play_collection([a, b, c, d, c])
            w.show_inspector("Queue")
            view = w.inspector.findChildren(QueueList)[-1]
            with patch.object(w, "prepare_following", wraps=w.prepare_following) as preload:
                w.move_queue([1], 1)
                self.assertIs(w.inspector.findChildren(QueueList)[-1], view)
                self.assertEqual(view.selection_rows(), [2])
                preload.assert_not_called()
                w.reorder_queue([1], 0)
                preload.assert_called_once()
                self.assertEqual(w.prepared_key, d)
                self.assertEqual(view.selection_rows(), [0])
            self.assertTrue(w.queue_save_timer.isActive())
            w.undo_queue()
            self.assertEqual(w.queue.upcoming, [b, d, c, c])
            w.shuffle_button.click()
            w.move_queue([0], 1)
            expected = w.queue.snapshot()
        finally:
            w.quit_player()
        self.assertEqual(PlayQueue(self.db.setting("session")).snapshot(), expected)

    def test_playlist_delta_history_and_drop_markers(self):
        from stoctave.playlist_editor import PlaylistEditor
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QDragLeaveEvent
        view = PlaylistEditor({i: "Repeated title" for i in range(100)})
        self.addCleanup(view.close)
        view.resize(250, 130)
        view.show()
        self.app.processEvents()
        view.setCurrentRow(1)
        view.item(3).setSelected(True)
        view.move_before(6)
        self.assertEqual(view.order()[:6], (0, 2, 4, 5, 1, 3))
        view.remove()
        self.assertEqual(view.order()[:5], (0, 2, 4, 5, 6))
        view.restore(-1)
        view.restore(-1)
        self.assertEqual(view.order(), tuple(range(100)))
        view.restore(1)
        view.step(-1)
        self.assertEqual(view.order()[:6], (0, 2, 4, 1, 3, 5))
        view.restore(1)
        self.assertEqual(view.count(), 100)
        view.scrollToTop()
        point = QPoint(15, view.viewport().height() - 2)
        view.edge_scroll.follow(point)
        view.edge_scroll.advance()
        self.assertGreater(view.verticalScrollBar().value(), 0)
        with patch.object(view, "marker_y", wraps=view.marker_y) as marker:
            view.set_drop_row(view.drop_row)
            marker.assert_not_called()
        view.dragLeaveEvent(QDragLeaveEvent())
        self.assertFalse(view.edge_scroll.isActive())
        self.assertIsNone(view.drop_row)
        view.clear()
        view.drag_target(point)
        self.assertEqual(view.drop_row, 0)

    def test_preview_coalesces_slow_checks_and_discards_stale_results(self):
        from stoctave.conversion import ConversionPreview
        from PySide6.QtWidgets import QWidget
        from threading import current_thread
        parent = QWidget()
        self.addCleanup(parent.close)
        render = Mock()
        preview = ConversionPreview(parent, [], render)
        started, proceed = Event(), Event()
        main = current_thread()
        calls = []

        def slow(tracks, folder, template, fmt, stopped):
            calls.append((template, current_thread() is main))
            started.set()
            proceed.wait(3)
            return [(None, str(i)) for i in range(500)]

        with patch("stoctave.conversion.plan", side_effect=slow):
            preview.request("dir", "old", "WAV")
            preview.poll()
            self.assertTrue(started.wait(2))
            preview.request("dir", "intermediate", "WAV")
            preview.request("dir", "latest", "WAV")
            preview.poll()
            proceed.set()
            preview.worker.join(3)
            preview.poll()
            render.assert_not_called()
            preview.worker.join(3)
            preview.poll()
            self.assertEqual(calls, [("old", False), ("latest", False)])
            render.assert_called_once_with([str(i) for i in range(50)], 500)
            preview.request("dir", "canceled", "FLAC")
            preview.stop()
            self.assertFalse(preview.timer.isActive())

    def test_metadata_and_progressive_waveform_are_scoped_to_the_source(self):
        from stoctave.waveform import WaveformLoader
        from stoctave.audius import PROFILE as public
        self.db.save_music_server(public)
        item = {"id": "x", "title": "Track", "artist": "Original", "duration": 120}
        track, = self.db.server_tracks(public, [item])
        self.db.apply_online_details([track], fields={"artist": "Credited"}, release="edition")
        fresh, = self.db.server_tracks(public, [item])
        self.assertEqual(fresh.artist, "Original")
        self.assertEqual(self.db.stream_metadata(fresh.id), {"artist": "Credited"})
        self.assertEqual(self.db.stream_metadata(self.remote.id), {})
        loader = WaveformLoader(None)
        loader.select(track)
        self.assertIsNone(loader.job)
        loader.record_peak(0, -6)
        loader.record_peak(60000, -3)
        self.assertEqual(len(loader.peaks), 1024)
        self.assertGreater(loader.peaks[512], loader.peaks[0])
        self.assertEqual(loader.peaks[1], -1.)
        loader.select(fresh)
        self.assertGreater(loader.peaks[0], 0.)
        loader.select(self.remote)
        self.assertEqual(loader.peaks, ())
        loader.select(None)
        self.assertFalse(loader.stream_bins)

    def test_spectrum_settles_and_resumes(self):
        from stoctave.ui import Spectrum
        for mirrored in (True, False):
            widget = Spectrum("#aaaaaa", "#111111", mirrored=mirrored)
            self.addCleanup(widget.close)
            widget.show()
            self.app.processEvents()
            widget.update_levels((-10, -8))
            widget.interpolation.setCurrentTime(100)
            widget.update_levels(())
            with patch("stoctave.ui.monotonic", return_value=widget.last_draw + .44):
                widget.interpolation.setCurrentTime(440)
            self.assertEqual(widget.display_levels, (0., 0.))
            self.assertTrue(0 < widget.opacity < 1)
            widget.update_levels((-8, -10))
            self.assertEqual(widget.opacity, 1)
            widget.interpolation.setCurrentTime(100)
            widget.update_levels(())
            widget.interpolation.setCurrentTime(540)
            self.assertFalse(widget.display_levels)
            widget.motion_enabled = lambda: False
            widget.update_levels((-20, -12))
            widget.update_levels(())
            self.assertFalse(widget.display_levels)

    def test_conversion_formats_during_playback_and_collision_safety(self):
        import os
        import shutil
        import subprocess
        from dataclasses import replace
        from stoctave.conversion import available, convert, plan, FORMATS
        from stoctave.library import embedded_art
        from mutagen import File
        from mutagen.flac import Picture

        binary = os.environ.get("STOCTAVE_TEST_FFMPEG") or shutil.which("ffmpeg")
        if not binary:
            self.skipTest("requires optional FFmpeg")
        local = self.db.track(self.locals()[0])
        src = self.root / "source.flac"
        subprocess.run([binary, "-v", "error", "-i", local.path, "-metadata", "title=Song", str(src)], check=True)
        audio = File(src)
        picture = Picture()
        picture.mime = "image/png"
        picture.type = 3
        picture.data = Path(playback.__file__).with_name("stoctave.png").read_bytes()
        audio.add_picture(picture)
        audio.save()
        original = src.read_bytes()
        track = replace(local, path=str(src), title="Song")
        formats = available(binary)
        self.assertIn("FLAC", formats)
        sink = Gst.ElementFactory.make("fakesink")
        sink.set_property("sync", True)
        engine = AudioEngine(sink)
        try:
            engine.load(local.path)
            for fmt in formats:
                with self.subTest(fmt=fmt):
                    jobs = plan([track], self.root, "{title}-" + fmt, fmt)
                    quality = 192 if FORMATS[fmt][2] else 24
                    report = []
                    result = convert(binary, jobs, fmt, 48000, quality, lambda: False, lambda *_: None, report)
                    self.assertEqual(result, (1, [], False))
                    out = jobs[0][1]
                    subprocess.run([binary, "-v", "error", "-xerror", "-i", str(out), "-map", "0:a:0",
                                    "-f", "null", "-"], check=True)
                    info = File(out)
                    self.assertAlmostEqual(info.info.length, 4, delta=.15)
                    if fmt == "WAV":
                        self.assertIn("artwork", report[0])
                    else:
                        self.assertEqual(embedded_art(out), picture.data)
                        self.assertEqual(report, [])
                    if fmt == "FLAC":
                        self.assertEqual(info["title"], ["Song"])
                        self.assertEqual(info.pictures[0].data, picture.data)
                        self.assertEqual(info.info.bits_per_sample, 24)
                        self.assertEqual(info.info.sample_rate, 48000)
                    with self.assertRaises(ValueError):
                        plan([track], self.root, "{title}-" + fmt, fmt)
            self.assertTrue(engine.position() > 0 or any(event == "ended" for event, _ in engine.poll()))
        finally:
            engine.close()
        self.assertEqual(src.read_bytes(), original)
        with self.assertRaises(ValueError):
            plan([track, track], self.root, "duplicate", "FLAC")
        jobs = plan([track], self.root, "cancel", "FLAC")
        stop = Mock(side_effect=[False, True, True])
        result = convert(binary, jobs, "FLAC", 0, 16, stop, lambda *_: None)
        self.assertTrue(result[2])
        self.assertFalse(jobs[0][1].exists())
        self.assertFalse(list(self.root.glob(".stoctave-*")))
        jobs[0][1].write_bytes(b"existing")
        progress = Mock()
        result = convert(binary, jobs + plan([track], self.root, "second", "FLAC"), "FLAC", 0, 16,
                         lambda: False, progress)
        self.assertEqual((result[0], len(result[1]), progress.call_count), (1, 1, 2))
        self.assertEqual(jobs[0][1].read_bytes(), b"existing")

    def test_quit_stops_local_discovery_before_releasing_profile(self):
        from time import sleep
        started, stopped = Event(), Event()

        def pending(db, stop):
            started.set()
            if stop.wait(3):
                db.local_counts()
                stopped.set()

        w = self.window()
        self.addCleanup(w.quit_player)
        with patch("stoctave.suggestions.suggestions", pending):
            w.navigate("Explore")
            self.assertTrue(started.wait(2))
            w.navigate("Home")
            w.quit_player()
            for _ in range(100):
                if w.closed:
                    break
                self.app.processEvents()
                sleep(.01)
            self.assertTrue(w.closed)
            self.assertTrue(stopped.is_set())

    def test_discovery_offline_outage_retry_and_empty_result(self):
        from PySide6.QtWidgets import QPushButton
        self.locals()
        self.db.write("UPDATE tracks SET album='Local record',artist='Ada',genre='Jazz'")
        self.db.configure("preferences", dict(offline=True, reduce_motion=True))
        w = self.window()
        self.addCleanup(w.quit_player)
        w.navigate("Explore")
        self.app.processEvents()
        page = w.explore_page.pages["Discover"]
        self.assertFalse(page.retry.isVisible())
        self.assertFalse(page.forward.isVisible())
        page.query.setText("remember this")
        with patch.object(page.client, "browse") as browse:
            page.submit_search()
            browse.assert_not_called()
        self.assertFalse(page.retry.isVisible())
        self.assertTrue(page.suggestions.isVisible())
        from stoctave.suggestions import suggestions
        page.suggestions.lookup.cancel()
        page.suggestions.populate(suggestions(self.db, Event()), "")
        album = next(b for b in page.suggestions.findChildren(QPushButton)
                     if b.text().startswith("Local record") and not b.isHidden())
        album.click()
        self.assertEqual(w.selection[0], "Album")
        w.go(-1)
        connectivity.set_offline(False)
        page.show_results(None, "Online lookup timed out.")
        self.assertTrue(page.retry.isVisible())
        page.query.setText("different text")
        with patch.object(page.inline, "start") as start:
            page.retry.click()
            start.assert_called_once()
            self.assertEqual(page.query.text(), "remember this")
        page.show_results([])
        self.assertFalse(page.retry.isVisible())
        self.assertFalse(page.forward.isVisible())
        self.assertTrue(page.suggestions.isVisible())
        page.show_results(None, "Invalid credentials")
        self.assertFalse(page.retry.isVisible())

    def test_station_retry_restores_filters_and_clears_on_success(self):
        from stoctave.explore import RadioPage
        w = self.window()
        self.addCleanup(w.quit_player)
        page = RadioPage(w)
        page.search.setText("Radio")
        page.filters["tag"].setText("Jazz")
        with patch.object(page.lookup, "start") as start:
            page.search_stations()
            start.call_args.args[1](None, "Online lookup timed out.")
            self.assertFalse(page.retry.isHidden())
            page.search.setText("Other")
            page.filters["tag"].clear()
            page.retry.click()
            self.assertEqual(page.search.text(), "Radio")
            self.assertEqual(page.filters["tag"].text(), "Jazz")
            start.call_args.args[1]([], "")
            self.assertTrue(page.retry.isHidden())

    def test_collection_actions_tags_and_home_resume(self):
        from PySide6.QtWidgets import QPushButton, QLabel
        ids = self.locals()
        self.db.write("UPDATE tracks SET artist='Sky',genre='Jazz',album='Sun'")
        self.db.mark_played(ids[1])
        self.db.write("UPDATE tracks SET release_type='single',album='Moon' WHERE id=?", (ids[0],))
        self.db.write("UPDATE tracks SET album_artist='Compilation',album='Stars' WHERE id=?", (ids[1],))
        self.db.configure("preferences", dict(reduce_motion=True, offline=True))
        w = self.window()
        self.addCleanup(w.quit_player)
        w.resize(1440, 850)
        w.navigate("Group", ("artist", "Sky"))
        self.app.processEvents()
        labels = {c.text() for c in w.page.findChildren(QLabel)}
        self.assertTrue({"Albums", "Singles", "Appears on"} <= labels)
        self.assertTrue(self.db.groups("folder", search=self.root.name))
        self.assertEqual(self.db.groups("genre", search="zz", sort="count"), [("Jazz", 4)])
        w.navigate("Album", self.db.edition_key(ids[0]))
        for _ in range(3):
            self.app.processEvents()
        self.assertEqual(w.active_table.verticalScrollBar().maximum(), 0)
        controls = {b.accessibleName(): b for b in w.page.findChildren(QPushButton) if b.isVisible()}
        controls["Add to favorites"].click()
        self.assertFalse(self.db.track(ids[0]).favorite)
        self.assertEqual(self.db.setting("favorite_collections")[0][2], "Moon")
        with patch.object(w, "play_collection") as play:
            controls["Shuffle"].click()
            self.assertEqual(play.call_args.args[0], [ids[0]])
        w.open_track(ids[0], playing=False)
        w.navigate("Home")
        self.app.processEvents()
        self.assertTrue(w.resume_panel.isVisible())
        self.assertEqual(w.feature_play.text(), "Resume")
        w.is_playing = True
        w.update_play_state()
        self.assertFalse(w.resume_panel.isVisible())
        w.is_playing = False
        w.navigate("Track", ids[0])
        self.app.processEvents()
        for name in ("Credits", "File details"):
            toggle = next(b for b in w.page.findChildren(QPushButton) if b.isVisible() and b.text() == name)
            toggle.click()
            self.assertTrue(toggle.isChecked())

    def test_scaled_settings_controls_desktop(self):
        from PySide6.QtCore import QPoint, QRect, Qt
        from stoctave.browse import home_sections
        self.db.configure("preferences", dict(language="pt-BR", reduce_motion=True, offline=True,
                                             home_order=["Radio", "Radio"], inspector=True))
        w = self.window()
        self.addCleanup(w.close)
        self.assertEqual(home_sections(w.settings)[:2], ["Radio", "Continue listening"])
        for width, height in ((480, 540), (720, 540), (900, 420), (1440, 860), (1920, 920)):
            w.resize(width, height)
            self.app.processEvents()
            self.assertEqual(w.icon_rail, width == 720)
            self.assertEqual(w.rail.isVisible(), width >= 600)
            from stoctave.ui import ChoiceBox
            positions = []
            for view in ("Songs", "Albums", "Favorites", "Artists", "Genres", "Folders"):
                w.navigate(view)
                self.app.processEvents()
                header = w.library_header
                self.assertEqual(header.tabs.isVisible(), width < 600)
                self.assertFalse(header.options.isVisible())
                self.assertEqual(header.toggle.isVisible(), view in ("Artists", "Albums", "Songs", "Favorites"))
                order = next(c for c in w.page.findChildren(ChoiceBox) if c.isVisible())
                positions.append([c.mapTo(w, QPoint()) for c in (header.title, header.description, order)])
                for item in (order, w.search, w.play_button, w.seekbar):
                    self.assertTrue(item.isVisible())
                    self.assertTrue(w.rect().contains(QRect(item.mapTo(w, QPoint()), item.size())))
                self.assertTrue(order.accessibleName())
                self.assertTrue(order.focusPolicy() & Qt.FocusPolicy.TabFocus)
            self.assertTrue(all(p == positions[0] for p in positions), positions)
            w.navigate("Home")
            self.assertTrue(w.library_header.options.isVisible())
        w.toggle_sidebar()
        self.assertTrue(w.library_header.tabs.isVisible())
        w.settings["views"] = {"Albums": {"sort": "popular"}}
        w.save_state()
        self.assertEqual(self.db.setting("preferences")["views"], w.settings["views"])

    def test_scaled_settings_controls_and_title(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QWidget
        from stoctave.ui import CheckBox, SettingsTabs, button, theme_palette, widget_palette, stylesheet
        for theme in ("Dark", "Light"):
            parent = QWidget()
            self.addCleanup(parent.close)
            colors = theme_palette(theme)
            parent.setPalette(widget_palette(colors))
            parent.setStyleSheet(stylesheet(colors))
            tabs = SettingsTabs(parent)
            tabs.addTab("Áudio")
            tabs.addTab("Library")
            tabs.resize(300, tabs.sizeHint().height())
            parent.show()
            self.app.processEvents()
            for selected in (0, 1):
                tabs.setCurrentIndex(selected)
                image = tabs.grab().toImage()
                rect = tabs.tabRect(selected)
                ratio = image.devicePixelRatio()
                center = rect.center().y()
                def pixel(x, y):
                    return image.pixelColor(int(x*ratio), int(y*ratio)).name()
                self.assertNotEqual(pixel(rect.left()+6, center), pixel(rect.left()+6, 1))
            check = CheckBox("Enable", parent)
            check.show()
            check.resize(130, 30)
            for state in (Qt.CheckState.Checked, Qt.CheckState.PartiallyChecked):
                check.setCheckState(Qt.CheckState.Unchecked)
                empty = check.grab().toImage()
                check.setCheckState(state)
                self.assertNotEqual(empty, check.grab().toImage())
            check.setDisabled(True)
            check.grab()
            title = button("Rádio Trend Trap Hits Brasil " * 3, lambda: None, style="trackLink")
            title.setParent(parent)
            title.resize(130, 26)
            title.show()
            title.show_keyboard_focus(True)
            self.assertFalse(title.grab().isNull())

    def test_control_scale_matrix(self):
        import os
        import subprocess
        import sys
        for scale in ("1", "1.25", "1.5", "2"):
            with self.subTest(scale=scale):
                subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(Path(__file__).parent),
                                "-p", "test_issue17.py", "-k", "scaled_settings_controls"],
                               env=dict(os.environ, QT_SCALE_FACTOR=scale),
                               check=True, timeout=45)

    def test_extension_lifecycle_compatibility_and_offline(self):
        from stoctave.extensions import KEY, installed, read_extension, change, search, validate
        from PySide6.QtWidgets import QMessageBox

        manifest = dict(api=1, id="example.search", name="Search", kind="metadata", revision=1,
                        endpoint="https://search.example/find", parameter="q")
        file = self.root / "extension.json"
        file.write_text(json.dumps(manifest))
        self.assertEqual(read_extension(file), manifest)
        for bad in ({"api": 2}, {"api": True}, {"kind": "native"}, {"command": "run"},
                    {"endpoint": "file:///music"}, {"endpoint": "https://user:pass@example.org/"},
                    {"endpoint": "https://127.0.0.1/"}, {"parameter": "q&other"}):
            with self.assertRaises(ValueError):
                validate(manifest | bad)
        file.write_bytes(bytes(4097))
        with self.assertRaises(ValueError):
            read_extension(file)
        self.db.configure(KEY, [None, {"manifest": {"api": 9}}, []])
        self.assertEqual(installed(self.db), {})
        change(self.db, manifest, "install")
        self.assertFalse(installed(self.db)[manifest["id"]][1])
        window = self.window()
        try:
            with patch("stoctave.connectivity.open_link") as open_link, patch.object(
                    QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes) as confirm:
                search(window, manifest, self.remote)
                confirm.assert_not_called()
                change(self.db, manifest, "enable")
                connectivity.set_offline(True)
                search(window, manifest, self.remote)
                confirm.assert_not_called()
                connectivity.set_offline(False)
                search(window, manifest, self.remote)
                open_link.assert_called_once_with(window, "https://search.example/find?q=Sample+Test")
                change(self.db, manifest, "disable")
                search(window, manifest, self.remote)
                confirm.assert_called_once()
                updated = manifest | {"revision": 2}
                change(self.db, updated, "install")
                with self.assertRaises(ValueError):
                    change(self.db, manifest, "install")
                self.assertFalse(installed(self.db)[manifest["id"]][1])
                change(self.db, updated, "remove")
                self.assertEqual(installed(self.db), {})
        finally:
            window.quit_player()

    def test_window_shuffle_restore_and_play_next_offline(self):
        a, b, c, d = self.locals()
        self.db.configure("preferences", {"offline": True, "waveform": False})
        with patch("socket.create_connection", side_effect=AssertionError) as network:
            w = self.window()
            try:
                w.play_collection([a, b, c, b])
                w.enqueue([d], next_up=True)
                w.shuffle_button.click()
                self.assertTrue(w.queue.shuffled)
                self.assertEqual(w.queue.peek(), d)
                w.enqueue([self.remote.id])
                w.remove_queue([2])
                w.undo_queue()
                w.save_state()
            finally:
                w.quit_player()
            w = self.window()
            try:
                self.assertFalse(w.is_playing)
                w.shuffle_button.click()
                self.assertEqual(w.queue.upcoming, [d, b, c, b, self.remote.id])
                w.next()
                self.assertEqual(w.current.id, d)
                w.previous()
                self.assertEqual(w.current.id, a)
                w.play_track(self.remote.id)
                self.assertFalse(w.is_playing)
                self.assertEqual(w.failed_server_key, self.remote.id)
                w.next()
                self.assertTrue(w.is_playing)
                self.assertEqual(w.current.id, d)
                network.assert_not_called()
            finally:
                w.quit_player()

    def test_navigation_bound_is_persisted_independently(self):
        key = self.locals()[0]
        w = self.window()
        try:
            w.queue.start([key])
            w.queue.repeat = 1
            for _ in range(10000):
                w.queue.advance()
            w.queue_dirty = True
            w.save_state()
            self.assertEqual(self.db.setting("session")["previous"], [key] * BACK_LIMIT)
            self.assertEqual(self.db.query("SELECT count(*) FROM listening_events"), [(0,)])
        finally:
            w.quit_player()

    def test_offline_blocks_all_clients_and_preserves_outbox(self):
        from stoctave.audius import Audius
        net, stop = Mock(), Event()
        connectivity.set_offline(True)
        actions = [lambda: ListenBrainz(net).validate("longtoken", stop),
                   lambda: published_releases(stop, net),
                   lambda: Subsonic(PROFILE, "secret", net).probe(stop),
                   lambda: OnlineClient(net).request("MusicBrainz", PROFILE.url, stop),
                   lambda: Audius.resolve("sample", net),
                   lambda: stream_candidates("https://radio.invalid/file.m3u", net)]
        for action in actions:
            with self.assertRaisesRegex(ValueError, "Offline mode"):
                action()
        event = self.db.mark_played(self.remote.id)
        self.assertTrue(queue_listen(self.db, "first", event, self.remote, 1700000000001))
        self.assertFalse(deliver(self.db, "first", "longtoken", ListenBrainz(net), stop))
        net.assert_not_called()
        self.assertEqual(self.db.query("SELECT started_at_ms,claim FROM listenbrainz_pending"), [(1700000000001, "")])

        connectivity.set_offline(False)

        def pause(*args):
            connectivity.set_offline(True)
            connectivity.require_network()

        client = Mock()
        client.submit.side_effect = pause
        self.assertFalse(deliver(self.db, "first", "longtoken", client, stop))
        client.submit.assert_called_once()
        self.assertEqual(self.db.query("SELECT delivery_unconfirmed,claim FROM listenbrainz_pending"), [(0, "")])

    def test_separate_reachability_and_redaction(self):
        def response():
            return BytesIO(b'{"subsonic-response":{"status":"ok"}}')
        provider = OnlineClient(Mock(side_effect=OSError("private detail")))
        client = Subsonic(PROFILE, "private token", Mock(side_effect=[
            response(), BytesIO(b'{"subsonic-response":{"status":"failed","error":{"code":0,"message":"unsupported"}}}'),
            response(), OSError("private path")]))
        stop = Event()
        with self.assertRaises(LookupError):
            provider.request("MusicBrainz", PROFILE.url, stop)
        client.probe(stop)
        with self.assertRaises(UnsupportedBrowse):
            client.browse(stop, "Genres")
        client.request("getPlaylists", stop)
        self.assertEqual(client.capabilities, {"getGenres": "Unavailable", "getPlaylists": "Supported"})
        with self.assertRaises(LookupError):
            client.request("ping", stop)
        provider.open_url = Mock(return_value=BytesIO(b"{}"))
        provider.request("Audius", PROFILE.url, stop)
        report = connectivity.report([client])
        self.assertNotIn("private", report.lower())
        self.assertIn("Audius — Reached", report)
        self.assertIn("Request failed", report)

    def test_full_queue_protects_uncertain_and_isolates_accounts(self):
        with closing(self.db.connect()) as db, db:
            for event in range(1, CAPACITY + 1):
                db.execute("INSERT INTO listening_events(id,track,played_at) VALUES(?,?,?)", (event, self.remote.id, event))
                db.execute("""INSERT INTO listenbrainz_pending(event,account,payload,delivery_unconfirmed,started_at_ms)
                    VALUES(?,?,'{}',?,?)""", (event, "a" if event < 100 else "b", int(event == 1), 1700000000000+event))
        event = self.db.mark_played(self.remote.id)
        queue_listen(self.db, "b", event, self.remote, 1800000000000)
        db = Catalog(self.db.directory)
        self.assertEqual(db.query("SELECT count(*) FROM listenbrainz_pending"), [(500,)])
        self.assertEqual(db.query("SELECT event FROM listenbrainz_pending WHERE event IN (1,2,100,501) ORDER BY event"),
                         [(1,), (2,), (501,)])
        db.write("UPDATE listenbrainz_pending SET delivery_unconfirmed=1")
        another = db.mark_played(self.remote.id)
        queue_listen(db, "a", another, self.remote, 1800000000001)
        self.assertFalse(deliver(db, "a", "longtoken", Mock(), Event()))
        self.assertEqual(db.setting("discarded_listens"), 2)
        self.assertEqual(db.query("SELECT count(*),max(event) FROM listenbrainz_pending"), [(500, 501)])
        self.assertEqual(db.query("SELECT count(*) FROM listening_events"), [(502,)])

    def test_local_picks_and_confirmed_versions(self):
        from stoctave.matching import local_picks, recording_candidates, evidence
        recording = "12169e15-ee17-4e29-98d9-099fd7a629e7"
        with patch("socket.create_connection", side_effect=AssertionError):
            self.assertFalse(any(tracks for _, tracks in local_picks(self.db)))
            a, b, c, d = self.locals()
            self.db.write("UPDATE tracks SET favorite=1,album='Original',artist='Sample' WHERE server_id=''")
            self.db.write("UPDATE tracks SET missing=1 WHERE id=?", (d,))
            self.assertEqual(len(local_picks(self.db)[1][1]), 1)
            self.db.mark_played(a)
            shelves = local_picks(self.db)
            self.assertFalse(shelves[1][1])
            self.assertEqual({row[0] for row in shelves[0][1]}, {b, c})
            self.assertFalse(any(row[0] == d for _, rows in shelves for row in rows))
            self.db.apply_online_details([self.remote], recording=recording)
            matches = lambda: recording_candidates(self.db, recording, "Sample", "Test")
            self.assertEqual(matches(), ([self.remote.id], True))
            self.db.apply_online_details([self.db.track(b)], recording=recording)
            self.assertEqual(matches(), ([b], True))
            self.db.apply_online_details([self.db.track(c)], recording=recording)
            self.assertEqual(matches(), ([b, c], True))
            for name in ("Studio", "Live", "Remastered", "Compilation"):
                conflicts = evidence(self.db.track(b), dict(album=name, duration=8000, artist="Sample"))
                self.assertEqual(conflicts, ["album", "duration"])

    def test_album_replacement_needs_confirmation_and_rechecks_ids(self):
        from PySide6.QtWidgets import QMessageBox
        from stoctave.lookup import apply
        tracks = [self.db.track(key) for key in self.locals()[:2]]
        self.db.apply_online_details(tracks[1:], release="saved", recording="song")
        w = self.window()
        try:
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm:
                apply(w, tracks, ("album", "artist"), release="different", fields={"year": "2000"})
                confirm.assert_called_once()
            self.assertEqual(self.db.online_details(tracks[1].id)[0], "saved")
            self.assertEqual(self.db.track(tracks[0].id).year, tracks[0].year)
            with self.assertRaisesRegex(ValueError, "saved match changed"):
                self.db.apply_online_details(tracks, release="different", confirmed_ids={})
            self.assertEqual(self.db.online_details(tracks[0].id)[0], "")
        finally:
            w.quit_player()

    def test_lyric_choice_and_timing_without_network(self):
        from stoctave.lyrics import selected_lyrics
        from stoctave.online import lyric_choices
        key = self.remote.id
        self.db.attach_lyrics(key, "[00:01.210] Local")
        self.db.apply_online_details([self.remote], lyrics="[00:01] Server", lyrics_provider="Music server")
        self.db.choose_lyrics(key, "saved", -250)
        with patch("socket.create_connection", side_effect=AssertionError):
            self.assertEqual(selected_lyrics(Catalog(self.db.directory), self.remote),
                             ("Music server", [(750, "Server")], -250))
            self.db.choose_lyrics(key, "attachment", 90)
            self.assertEqual(selected_lyrics(self.db, self.remote)[1], [(1300, "Local")])
            self.assertEqual(lyric_choices([], self.remote), [])
            self.assertEqual(lyric_choices([{"instrumental": True}], self.remote)[0][1], "Instrumental")

    def test_radio_expiry_and_manual_skip(self):
        from stoctave.sources import RadioTimer
        timer = RadioTimer(1)
        timer.expired(0, True)
        timer.expired(1, True)
        timer.expired(2, False)
        timer.expired(12, True)
        self.assertEqual(timer.remaining, 59)
        a, b, *_ = self.locals()
        station = self.db.station("https://radio.invalid/live", "Live", saved=True)
        self.db.configure("preferences", {"radio_minutes": 1, "waveform": False})
        w = self.window()
        try:
            with patch.object(w, "start_radio"):
                w.play_track(station)
                w.enqueue([a, b])
                w.engine.wanted = Gst.State.PLAYING
                w.radio_timer.remaining = .1
                from time import monotonic
                w.radio_timer.last = monotonic()-.5
                w.poll_audio()
                self.assertEqual(w.current.id, a)
                w.play_track(station)
                w.next()
                self.assertEqual(w.current.id, b)
                self.assertFalse(self.db.query("SELECT * FROM listenbrainz_pending"))
        finally:
            w.quit_player()
