"""Compare Qt captures at fixed physical resolutions. Run once per QT_SCALE_FACTOR."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QLabel
from stoctave import playback
from stoctave.app import Window
from stoctave.library import Catalog, scan
from stoctave.playback import AudioEngine, Gst

CASES = [
    (640, 540, 100, "Dark", "en"), (720, 1280, 155, "Light", "pt-BR"),
    (1024, 768, 85, "OLED", "en"), (1280, 720, 100, "Dark", "pt-BR"),
    (1920, 1080, 155, "Light", "en"), (3440, 1440, 100, "OLED", "pt-BR"),
    (3840, 2160, 85, "Dark", "en"),
]


def run(directory, music, output):
    app = QApplication([])
    app.setStyle("Fusion")
    Gst.init(None)
    db = Catalog(directory)
    assert scan(db, [music], playback, lambda *_: None, lambda: False)[0]
    ratio = app.primaryScreen().devicePixelRatio()
    result = {}
    output.mkdir(exist_ok=True, parents=True)
    for width, height, scale, theme, language in CASES:
        if width / ratio < 455 or height / ratio < 380:
            continue
        db.configure("preferences", dict(theme=theme, language=language, scale=scale, reduce_motion=True,
                                         accent="#0e9b78" if theme == "OLED" else "", waveform=False))
        win = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
        win.resize(round(width / ratio), round(height / ratio))
        win.show()
        key = f"{width}x{height}-{scale}-{theme}-{language}"

        def bounds(widget):
            pos = widget.mapTo(win, QPoint())
            return [pos.x(), pos.y(), widget.width(), widget.height()]

        def capture(name):
            QTest.qWait(45)
            assert win.grab().save(str(output / f"{key}-{name}.png"))

        try:
            for page in ("Home", "Albums", "Songs", "Favorites"):
                win.navigate(page)
                capture(page)
                title = next(t for t in win.page.findChildren(QLabel, "heading") if t.isVisible())
                tabs = [b for b in win.page.findChildren(QPushButton, "tab") if b.isVisible()]
                result[key + page] = dict(title=bounds(title), tabs=list(map(bounds, tabs)),
                                          controls=[bounds(w) for w in (win.search, win.play_button, win.seekbar)])
            win.navigate("Home")
            QTest.qWait(40)
            tab = next((b for b in win.page.findChildren(QPushButton, "tab") if b.isVisible()), win.library_header.options)
            tab.setFocus(Qt.FocusReason.TabFocusReason)
            QTest.mouseMove(tab, tab.rect().center())
            capture("focus-hover")
            tab.setDown(True)
            capture("pressed")
            tab.setDown(False)
            tab.setEnabled(False)
            capture("disabled")
            win.navigate("Explore")
            capture("discover")
            win.preferences()
            capture("settings")
            win.leave_preferences()
            win.set_mode("Focus")
            capture("focus")
            win.set_mode("Mini player")
            capture("mini")
        finally:
            win.quit_player()
            app.processEvents()
    (output / "bounds.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("music", type=Path)
    parser.add_argument("output", type=Path)
    cli = parser.parse_args()
    with TemporaryDirectory() as tmp:
        run(tmp, cli.music.resolve(), cli.output)
