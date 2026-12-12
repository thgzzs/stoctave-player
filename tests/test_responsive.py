"""Regression checks for narrow panes, changing aspect ratios and library artwork."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

from stoctave.app import Window
from stoctave.library import Catalog
from stoctave.playback import AudioEngine, Gst


class ResponsiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        Gst.init(None)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Catalog(directory.name)
        self.db.configure("preferences", dict(scale=155, language="pt-BR", reduce_motion=True))
        for index, (artist, art) in enumerate((("A · B", "cover.png"), ("A", ""), ("", ""))):
            self.db.write("""INSERT INTO tracks(path,title,artist,album,album_artist,genre,year,disc,number,mtime,size,codec,duration,rate,depth,
                             channels,bitrate,artwork,added) VALUES (?,?,?,'Studio','','','',0,0,0,0,'FLAC',9000,44100,
                             16,2,0,?,0)""",
                          (str(Path(directory.name) / f"{index}.flac"), "A long title " * 8, artist, art))
        self.tracks = self.db.tracks(sort="added", ids=True)
        self.playlist = self.db.write("INSERT INTO playlists(name) VALUES ('Studio')")
        self.db.playlist_add(self.playlist, self.tracks)

    def player(self):
        window = Window(self.db, AudioEngine(Gst.ElementFactory.make("fakesink")))
        self.addCleanup(window.quit_player)
        window.resize(455, 380)
        window.show()
        return window

    def test_representative_art_keeps_counts_and_ignores_empty_covers(self):
        groups = self.db.groups("artist", with_art=True)
        self.assertEqual([tuple(row) for row in groups],
                         [("", 1, ""), ("A", 2, "cover.png"), ("B", 1, "cover.png")])
        self.assertEqual([tuple(row) for row in self.db.groups("artist", 1, 1)], [("A", 2)])
        self.db.write("UPDATE tracks SET genre='Jazz · Blues · Jazz · ' WHERE artist='A'")
        self.assertEqual([tuple(row) for row in self.db.groups("genre")], [("", 2), ("Blues", 1), ("Jazz", 1)])
        self.assertEqual([tuple(row) for row in self.db.albums(search="Studio")],
                         [tuple(row) for row in self.db.albums()])

    def test_small_pages_reveal_content_after_queue(self):
        window = self.player()
        window.show_inspector("Queue")
        self.assertFalse(window.center.isVisible())
        for view, detail in (("Home", None), ("Track", self.tracks[0]), ("Playlist", self.playlist),
                             ("Explore", None), ("Songs", None)):
            with self.subTest(view=view):
                window.navigate(view, detail)
                if view == "Explore":
                    window.explore_page.switch("Music servers")
                QTest.qWait(35)
                self.assertTrue(window.center.isVisible())
                areas = [area for area in window.center.findChildren(QScrollArea) if area.isVisible()]
                self.assertTrue(areas)
                for area in areas:
                    self.assertEqual(area.horizontalScrollBar().maximum(), 0)
        table = window.active_table
        table.selectRow(1)
        window.enqueue(self.tracks)
        queue = window.queue.dump()
        for width, height in ((1920, 820), (480, 850), (1180, 600), (455, 380)):
            window.resize(width, height)
            QTest.qWait(35)
            self.assertIs(window.active_table, table)
            self.assertEqual(table.currentIndex().row(), 1)
            self.assertEqual(window.queue.dump(), queue)
            if width <= 480:
                self.assertTrue(table.isColumnHidden(3))
            elif width == 1920:
                self.assertFalse(table.isColumnHidden(3))
            for control in (window.search, window.import_button, window.seekbar):
                self.assertTrue(window.rect().contains(QRect(control.mapTo(window, QPoint()), control.size())))

    def test_inspector_cover_reserves_scrollbar_gutter(self):
        self.db.configure("preferences", dict(scale=100, inspector=True, reduce_motion=True))
        window = self.player()
        window.current = self.db.track(self.tracks[0])
        window.update_inspector()
        for height in (625, 960, 380):
            window.resize(1020, height)
            QTest.qWait(35)
            scroll = window.inspector_scroll
            self.assertTrue(scroll.isVisible())
            self.assertLessEqual(window.inspector_cover.width(), scroll.viewport().width())
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

    def test_focus_keeps_art_and_credits_separate(self):
        window = self.player()
        window.set_mode("Focus")
        stage = window.mode_track
        title = "Long title " * 12
        stage.display(window.art, "", title, "Artist")
        for width, height in ((455, 380), (480, 860), (2200, 720), (1024, 768)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                QTest.qWait(35)
                self.assertEqual(stage.cover.width(), stage.cover.height())
                self.assertEqual(stage.title.accessibleName(), title)
                for line in (stage.title, stage.credit):
                    self.assertTrue(line.isVisible())
                    self.assertTrue(stage.rect().contains(line.geometry()))
                    self.assertFalse(stage.cover.geometry().intersects(line.geometry()))
                self.assertTrue(stage.rect().contains(stage.cover.geometry()))
                self.assertFalse(stage.credit.geometry().intersects(stage.title.geometry()))
