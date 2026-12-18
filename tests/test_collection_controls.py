"""Collection presentation, artist photo consent and streamed track actions."""
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea
from stoctave import commons, connectivity, lookup
from stoctave.app import Window
from stoctave.library import Catalog, MusicServer
from stoctave.online import LookupError
from stoctave.playback import AudioEngine, Gst
from stoctave.ui import AlbumGrid, CoverLabel, contrast


class CollectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        Gst.init(None)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(connectivity.set_offline, False)
        self.db = Catalog(temp.name)
        self.db.configure("preferences", dict(theme="Light", reduce_motion=True))
        self.w = Window(self.db, AudioEngine(Gst.ElementFactory.make("fakesink")))
        self.addCleanup(self.w.quit_player)
        self.w.resize(1440, 850)
        self.w.show()
        self.app.processEvents()

    def test_artist_layout_and_appearance(self):
        self.db.write("""INSERT INTO tracks(path,title,artist,album,album_artist,genre,year,disc,number,mtime,
            size,codec,duration,rate,depth,channels,bitrate,artwork,added)
            VALUES ('a','Test','Singer','Record','','','',1,1,0,0,'FLAC',5000,48000,16,2,0,'',0)""")
        w = self.w
        w.navigate("Artists")
        self.app.processEvents()
        self.assertEqual(w.active_scroll.findChild(AlbumGrid).preferred, 180)
        self.assertTrue(w.active_scroll.findChild(CoverLabel).circle)
        w.library_header.toggle.click()
        self.app.processEvents()
        self.assertTrue(w.active_scroll.findChild(CoverLabel).circle)
        self.assertFalse(w.settings["artist_grid"])
        self.assertTrue(w.album_grid)
        w.preferences()
        settings = w.settings_view
        self.assertEqual(settings.artwork_size.currentData(), 180)
        settings.artwork_size.setCurrentIndex(settings.artwork_size.findData(104))
        settings.artist_banners.setChecked(False)
        with patch.object(w, "run_maintenance") as maintenance:
            next(b for b in settings.findChildren(QPushButton) if b.text() == "Library health…").click()
            maintenance.assert_called_once_with("health")
        settings.apply()
        w.navigate("Albums")
        self.assertEqual(w.active_scroll.findChild(AlbumGrid).preferred, 104)
        self.assertFalse(w.settings["artist_banners"])

    def test_stream_actions_and_details_contrast(self):
        server = self.db.save_music_server(MusicServer("demo", "Demo", "https://example.invalid", "user"))
        track, = self.db.server_tracks(server, [dict(id="1", title="Test", duration=100)])
        w = self.w
        w.navigate("Track", track.id)
        for _ in range(5):
            self.app.processEvents()
        buttons = {b.text(): b for b in w.page.findChildren(QPushButton) if b.isVisible()}
        row = [buttons[n] for n in ("Online lookup", "Retry server track", "Sign in…")]
        self.assertEqual(len({(b.mapTo(w, QPoint()).y(), b.height()) for b in row}), 1)
        self.assertLess(max(b.width() for b in row), 240)
        colors = []

        def sample():
            dialog = self.app.activeModalWidget()
            panel = dialog.findChild(QScrollArea).widget()
            colors.append(panel.grab().toImage().pixelColor(0, 0))
            dialog.reject()

        QTimer.singleShot(50, sample)
        lookup.preview_details(w, track, {"title": "Different"}, 1, None, "")
        self.assertGreaterEqual(contrast(colors[0], w.colors()["text"]), 4.5)

    def test_commons_preserves_existing_photo_until_confirmed(self):
        client = self.w.online_client = Mock()
        thumb = "https://thumb.wikimedia.org/wikipedia/commons/thumb/a/b/photo.jpg"
        meta = {"Artist": {"value": "<a>Alex &amp; Sam</a>"}, "LicenseShortName": {"value": "CC BY 4.0"}}
        info = dict(mime="image/jpeg", thumburl=thumb, extmetadata=meta)
        client.data.return_value = {"query": {"pages": [
            dict(pageid=i, title="File:Photo.jpg", imageinfo=[value])
            for i, value in enumerate((dict(info, thumburl="https://example.invalid/"), dict(info, extmetadata={}), info))
        ]}}
        client.request.return_value = b"mock photo"
        self.db.configure("artist_photos", {"Singer": "original"})
        connectivity.set_offline(True)
        commons.find_photo(self.w, "Singer")
        client.data.assert_not_called()
        connectivity.set_offline(False)
        with (patch("PySide6.QtWidgets.QInputDialog.getText", return_value=("Singer", True)),
              patch.object(lookup, "choose", return_value=0) as choose,
              patch.object(lookup, "preview_cover", side_effect=[False, True])):
            commons.find_photo(self.w, "Singer")
            self.assertEqual(choose.call_args.args[-1], ["File:Photo.jpg"])
            self.assertEqual(self.db.setting("artist_photos")["Singer"], "original")
            commons.find_photo(self.w, "Singer")
            self.assertEqual(client.request.call_args.args[1], thumb)
        saved = self.db.setting("artist_photo_credits")["Singer"]
        self.assertEqual(saved["credit"], "Alex & Sam · CC BY 4.0")
        self.assertEqual(saved["source"], "https://commons.wikimedia.org/?curid=2")
        self.w.apply_cover("artist", "Singer", "")
        self.assertEqual(self.db.setting("artist_photo_credits"), {})
        client.data.return_value = {"error": {"code": "busy"}}
        with self.assertRaises(LookupError):
            commons.search(client, "Singer", Event())
