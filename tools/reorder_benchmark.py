"""Compare adjacent moves on synthetic data. Run with PYTHONPATH=src in either checkout."""
from contextlib import closing
from math import ceil
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from stoctave.app import Window
from stoctave.explore import RadioPage
from stoctave.library import Catalog
from stoctave.playback import AudioEngine, Gst


def measure(app, move):
    samples = []
    for i in range(22):
        start = perf_counter()
        move(i % 2, 1 if i % 2 == 0 else -1)
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if i >= 2:
            samples.append(1000 * (perf_counter() - start))
    return round(median(samples), 2), round(sorted(samples)[ceil(.95 * len(samples)) - 1], 2)


def benchmark(app, size):
    with TemporaryDirectory() as root:
        catalog = Catalog(root)
        with closing(catalog.connect()) as db, db:
            db.executemany("INSERT INTO radio_stations(url,name,saved,station_order) VALUES(?,?,1,?)",
                           ((f"https://example.invalid/{i}", str(i), i) for i in range(size)))
        window = Window(catalog, AudioEngine(Gst.ElementFactory.make("fakesink")))
        page = RadioPage(window)
        try:
            page.resize(820, 620)
            page.show()
            app.processEvents()
            radio = measure(app, page.move_station)
            assert page.tracks == catalog.stations()
            page.close()
            window.queue.start([-i for i in range(1, size + 1)])
            window.show()
            window.show_inspector("Queue")
            app.processEvents()
            original = window.queue.snapshot()
            queue = measure(app, lambda row, delta: window.move_queue([row], delta))
            assert window.queue.snapshot() == original
            print(size, *radio, *queue)
        finally:
            window.quit_player()


if __name__ == "__main__":
    qt = QApplication([])
    Gst.init(None)
    print("rows radio_p50_ms radio_p95_ms queue_p50_ms queue_p95_ms")
    for count in (10, 100, 1000, 5000, 10000):
        benchmark(qt, count)
