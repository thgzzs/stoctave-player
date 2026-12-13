"""Separate Linux metadata trace for the generated 15-track fixture only."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


def player(directory, music, mode, seconds):
    from PySide6.QtWidgets import QApplication
    from stoctave.app import Window
    from stoctave.library import Catalog
    from stoctave.playback import AudioEngine, Gst

    app = QApplication([])
    app.setStyle("Fusion")
    Gst.init(None)
    sink = Gst.ElementFactory.make("fakesink")
    sink.set_property("sync", True)
    catalog = Catalog(directory / "profile")
    window = Window(catalog, AudioEngine(sink))
    window.resize(1440, 900)
    window.show()
    window.add_root(str(music))

    def pump(seconds):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            app.processEvents()
            time.sleep(.01)

    try:
        while window.scan_thread:
            pump(.1)
        assert len(catalog.tracks()) == 15
        if mode == "playing":
            window.queue.repeat = 2
            track = catalog.tracks(group=("album", ("After the Rain", "Iona Grey")), sort="album")[0]
            window.play_collection([track.id])
        pump(4)
        assert mode == "idle" or window.position > 0
        (directory / "trace-start").write_text(str(os.getpid()))
        pump(seconds)
        (directory / "trace-end").touch()
        assert mode == "idle" or window.is_playing
    finally:
        window.quit_player()


def metadata_counts(lines, directory, music):
    active = False
    counts = {"music": Counter(), "catalog": Counter()}
    for line in lines:
        if str(directory / "trace-start") in line:
            active = True
        if str(directory / "trace-end") in line:
            return counts
        if active and (match := re.search(r'\b(openat|getdents64|newfstatat|statx|stat|lstat)\(', line)):
            if str(music) in line:
                counts["music"][match[1]] += 1
            elif str(directory / "profile" / "library.sqlite3") in line:
                counts["catalog"][match[1]] += 1
    raise ValueError("Missing trace markers")


def measure(music, mode, seconds, expected):
    with tempfile.TemporaryDirectory() as scratch:
        directory = Path(scratch)
        trace = directory / "syscalls"
        markers = directory / "markers"
        command = ["strace", "-f", "-y", "-s", "1024", "-o", str(trace), "-e",
                   "trace=openat,getdents64,newfstatat,statx,stat,lstat", sys.executable, __file__,
                   "--player", scratch, str(music), mode, str(seconds)]
        with subprocess.Popen(command, env=dict(os.environ, STOCTAVE_SCAN_TRACE=str(markers))) as child:
            ready = directory / "trace-start"
            while not (ready.exists() and ready.stat().st_size):
                if child.poll() is not None:
                    raise RuntimeError("Player failed before measurement")
                time.sleep(.1)
            samples = subprocess.run(["pidstat", "-d", "-p", ready.read_text(), "1", str(seconds-1)],
                                     check=True, text=True, capture_output=True)
            if child.wait(timeout=20):
                raise RuntimeError("Player failed during measurement")
        scans = [row for row in map(json.loads, markers.read_text().splitlines())
                 if row["phase"] == "end" and row["reason"] == "timer"]
        with trace.open(errors="replace") as lines:
            counts = metadata_counts(lines, directory, music)
        print(mode, os.environ.get("PYTHONPATH"), seconds, "seconds", len(scans), "timer scans",
              json.dumps(counts), samples.stdout.splitlines()[-1], flush=True)
        assert len(scans) == expected and all(row["unchanged"] == 15 and not row["failed"] for row in scans)
        if expected:
            assert counts["music"]["getdents64"] > 0


if __name__ == "__main__":
    if sys.argv[1] == "--player":
        player(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], int(sys.argv[5]))
    else:
        measure(Path(sys.argv[1]).resolve(), sys.argv[2], 210, int(sys.argv[3]))
