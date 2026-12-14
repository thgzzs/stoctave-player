"""Disposable library, clocked playback and queue stress. No network or media writes."""
import argparse
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic, process_time, sleep

from PySide6.QtWidgets import QApplication
from benchmark import rss
from stoctave import playback
from stoctave.app import Window
from stoctave.library import Catalog, scan
from stoctave.playback import AudioEngine, Gst
import os


def summary(values):
    if not values:
        return []
    return [round(v, 2) for v in (median(values), sorted(values)[int(.95 * len(values))], max(values))]


def measure(root, collection, seconds, length, visual):
    app = QApplication([])
    Gst.init(None)
    db = Catalog(root)
    db.configure("preferences", {"offline": True, "reduce_motion": True,
                                 "visual": visual or "spectrum", "dsp": {"spectrum": bool(visual)}})
    started = monotonic()
    imported = scan(db, [collection], playback, lambda *_: None, lambda: False)
    elapsed = monotonic()-started
    rows = db.tracks(limit=-1, sort="album")
    assert rows and all(not row.streamed for row in rows)
    sink = Gst.ElementFactory.make("fakesink")
    sink.set_property("sync", True)
    sink.set_property("signal-handoffs", True)
    stalls, last = [], []

    def handoff(_sink, buf, _pad):
        now = monotonic()
        if last:
            gap = now - last[0]
            if gap > .05:
                stalls.append(round(1000 * gap, 2))
        last[:] = [now + buf.duration / Gst.SECOND]

    sink.connect("handoff", handoff)
    w = Window(db, AudioEngine(sink))
    try:
        w.resize(1280, 800)
        w.show()
        app.processEvents()
        w.navigate("Albums")
        app.processEvents()
        grid = []
        for run in range(2):
            if not run:
                w.art.cache.clear()
                w.art.cache_bytes = 0
            bar = w.active_scroll.verticalScrollBar()
            latencies = []
            for i in range(20):
                before = monotonic()
                bar.setValue(int(bar.maximum() * (i % 10) / 9))
                app.processEvents()
                w.active_scroll.viewport().grab()
                latencies.append((monotonic()-before)*1000)
            grid.append(summary(latencies))
        if visual:
            w.show_inspector("Playing")
        w.queue.repeat = 1
        start = monotonic()
        w.play_collection([rows[i % len(rows)].id for i in range(length)])
        first = None
        scans = changes = pending = 0
        current = w.current.id
        delays, memory = [], []
        longest = []
        phases = {}
        for method in ("save_state", "poll_audio", "update_inspector", "render", "update_transport"):
            original = getattr(w, method)

            def timed(*args, action=original, name=method, **kwargs):
                began = monotonic()
                try:
                    return action(*args, **kwargs)
                finally:
                    phases[name] = max(phases.get(name, 0), round(1000 * (monotonic() - began), 2))

            setattr(w, method, timed)
        cpu = process_time()
        previous = start
        while monotonic() - start < seconds:
            app.processEvents()
            now = monotonic()
            if first is None and last:
                first = (now-start)*1000
            if now - start >= 5 + scans * 60 and not w.scan_thread:
                w.import_paths([str(collection)])
                scans += 1
            pending = max(pending, len(w.pending_imports))
            if w.current.id != current:
                changes += 1
                current = w.current.id
            if now - start >= len(memory):
                memory.append(rss(os.getpid()))
            interval = (now-previous)*1000
            if len(delays) < 60000:
                delays.append(interval)
            else:
                # Keep memory bounded on overnight runs, with a separate all-time maximum.
                delays[int((now-start)*100) % len(delays)] = interval
            if not longest or interval > longest[0]:
                longest = [round(interval, 2), round(now-start, 2), w.current.id, bool(w.scan_thread)]
            previous = now
            sleep(.01)
        print(json.dumps(dict(tracks=len(rows), covers=len({row.artwork for row in rows if row.artwork}),
                              import_s=elapsed, queue=length, seconds=seconds, changes=changes,
                              scans=scans, deferred_max=pending, cpu_seconds=process_time()-cpu,
                              first_output_observed_ms=first, grid_ms=grid, loop_ms=summary(delays),
                              visual=visual, max_call_ms=phases, worst_ms_at_s_track_scanning=longest,
                              memory_mib=[memory[0], max(memory), memory[-1]], output_gaps_over_50ms=stalls,
                              art_cache_bytes=w.art.cache_bytes, previous=len(w.queue.previous)), indent=2))
    finally:
        w.quit_player()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection", type=Path)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--queue", type=int, default=100000)
    parser.add_argument("--visual", choices=["vu", "scope", "spectrum"])
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        measure(Path(temp), args.collection.resolve(), args.seconds, args.queue, args.visual)
