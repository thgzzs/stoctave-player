"""Library navigation must not move under a stationary pointer."""
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from stoctave.app import Window
from stoctave.library import Catalog
from stoctave.playback import AudioEngine, Gst


class HeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        Gst.init(None)
        cls.app.setStyle("Fusion")

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Catalog(folder.name)

    def populate(self):
        for i in range(40):
            self.db.write("""INSERT INTO tracks(path,title,artist,album,album_artist,genre,year,disc,number,mtime,
                size,codec,duration,rate,depth,channels,bitrate,artwork,added,favorite)
                VALUES (?,?,'Artist',?,'','','',1,1,0,0,'FLAC',6000,48000,16,1,0,'',0,1)""",
                (f"fixture-{i}.flac", f"Cut {i}", f"Record {i}"))

    def window(self, scale=100):
        self.db.configure("preferences", dict(scale=scale, language="pt-BR", reduce_motion=True))
        w = Window(self.db, AudioEngine(Gst.ElementFactory.make("fakesink")))
        self.addCleanup(w.quit_player)
        w.resize(1366, 768)
        w.show()
        return w

    def bounds(self, w):
        for _ in range(3):
            self.app.processEvents()
        title, = [b for b in w.page.findChildren(QLabel, "heading") if b.isVisible()]
        buttons = [b for b in w.page.findChildren(QPushButton, "tab") if b.isVisible()]
        if w.rail.isVisible():
            self.assertFalse(buttons)
            buttons = [next(b for b in w.rail.findChildren(QPushButton, "nav")
                            if b.isVisible() and b.accessibleName() == w.text(key))
                       for key in w.library_header.pages]
        self.assertEqual(len(buttons), 4)
        point = title.mapTo(w, QPoint())
        baseline = point.y() + (title.height() - title.fontMetrics().height()) // 2 + title.fontMetrics().ascent()
        bounds = []
        for b in buttons:
            box = QRect(b.mapTo(w, QPoint()), b.size())
            self.assertTrue(w.rect().contains(box))
            self.assertGreaterEqual(b.width(), b.fontMetrics().horizontalAdvance(b.text()) + 8)
            self.assertFalse(any(box.intersects(other) for other in bounds))
            bounds.append(box)
        return (point, baseline, title.font().pixelSize(), title.font().weight(), bounds), buttons

    def cycle(self, w):
        w.navigate("Home")
        initial, controls = self.bounds(w)
        for index, name in ((1, "Albums"), (2, "Songs"), (3, "Favorites"), (0, "Home")):
            point = initial[-1][index].center()
            button = controls[index]
            QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=button.mapFrom(w, point))
            self.assertEqual(w.selection[0], name)
            if name == "Albums":
                w.toggle_album_view()
                self.assertEqual(self.bounds(w)[0], initial)
                w.toggle_album_view()
            scroll = w.active_scroll.verticalScrollBar()
            scroll.setValue(scroll.maximum())
            actual, controls = self.bounds(w)
            self.assertEqual(actual, initial)
            self.assertTrue(controls[index].property("chosen"))
            self.assertTrue(controls[index].rect().contains(controls[index].mapFrom(w, point)))
        return initial

    def test_empty_populated_scroll_and_panels(self):
        w = self.window()
        empty = self.cycle(w)
        self.populate()
        self.assertEqual(empty, self.cycle(w))
        w.toggle_sidebar()
        self.cycle(w)
        w.toggle_inspector()
        self.cycle(w)
        w.split.setSizes([210, 500, 330])
        self.cycle(w)

    def test_sorted_album_grid_returns_to_its_scroll_position(self):
        from stoctave.ui import AlbumCard
        self.populate()
        w = self.window()
        w.resize(720, 640)
        from stoctave.ui import ChoiceBox
        w.navigate("Albums")
        self.app.processEvents()
        order = next(c for c in w.page.findChildren(ChoiceBox) if c.isVisible())
        order.setCurrentIndex(order.findData("popular"))
        for _ in range(6):
            self.app.processEvents()
        cards = w.active_scroll.findChildren(AlbumCard)
        self.assertEqual(len(cards), 24)
        bar = w.active_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        position = bar.value()
        self.assertGreater(position, 0)
        cards[-1].click()
        self.assertEqual(w.selection[0], "Album")
        w.go(-1)
        for _ in range(6):
            self.app.processEvents()
        self.assertEqual(w.selection[0], "Albums")
        self.assertEqual(w.sort, "popular")
        self.assertEqual(w.active_scroll.verticalScrollBar().value(), position)

    def test_translated_tabs_keyboard_and_scale(self):
        self.populate()
        for scale in (85, 155):
            w = self.window(scale)
            for size in ((640, 780), (1024, 768), (1920, 900)):
                w.resize(*size)
                self.cycle(w)
                if w.rail.isVisible():
                    w.toggle_sidebar()
                    if w.rail.isVisible():
                        w.toggle_sidebar()
                    self.cycle(w)
                _, controls = self.bounds(w)
                controls[0].setFocus(Qt.FocusReason.TabFocusReason)
                for old, new in zip(controls, controls[1:]):
                    QTest.keyClick(old, Qt.Key.Key_Tab)
                    self.assertTrue(new.hasFocus())
                    self.assertTrue(new.property("keyboardFocus"))
            w.hide()

    def test_mini_top_and_recovery_keep_normal_preference(self):
        w = self.window()
        w.settings.update(always_on_top=False, mini_top=True)
        w.set_mode("Mini player")
        self.assertTrue(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        w.move(-5000, -5000)
        w.keep_on_screen()
        self.assertTrue(w.screen().availableGeometry().contains(w.frameGeometry().center()))
        w.resize(520, w.height())
        w.set_mode("")
        self.assertFalse(w.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        w.set_mode("Mini player")
        self.assertEqual(w.width(), 520)

    def test_bypass_does_not_discard_settings(self):
        w = self.window()
        profile = w.dsp | dict(bypass=True, bands=[4]*10, preamp=6, balance=.4, replaygain=True,
                               limiter=True, auto_headroom=True)
        active = w.output_dsp(profile, False)
        self.assertFalse(any(active["bands"]))
        self.assertFalse(any(active[key] for key in ("preamp", "balance", "limiter", "auto_headroom", "replaygain")))
        self.assertEqual(profile["bands"], [4]*10)
        self.assertTrue(w.output_dsp(profile | {"bypass": False}, False)["limiter"])

    def test_device_tuning_is_explicit_and_separate_from_volume(self):
        w = self.window()
        w.preferences()
        page = w.settings_view
        page.device.addItem("Headphones", "phones")
        page.device.setCurrentIndex(page.device.count()-1)
        page.tunings["phones"] = dict(bands=[-1]*10, preamp=-5, balance=5, limiter=False, auto_headroom=True)
        page.select_tuning()
        self.assertTrue(page.load_tuning.isEnabled())
        self.assertEqual(page.preamp.value(), 0)
        page.load_tuning.click()
        self.assertEqual(page.tuning_bands, [-1]*10)
        self.assertEqual(page.preamp.value(), -5)
        self.assertEqual(w.dsp["preamp"], 0)
        page.device.setCurrentIndex(0)
        self.assertFalse(page.load_tuning.isEnabled())
        self.assertFalse(page.remember_tuning.isEnabled())
