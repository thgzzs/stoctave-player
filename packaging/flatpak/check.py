"""Run inside a network-isolated Flatpak with a disposable library."""
import time
start = time.monotonic()

import resource
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, "/app/lib")
from PySide6.QtWidgets import QApplication
from stoctave.app import Window
from stoctave.library import Catalog
from stoctave.listenbrainz_ui import ListenSync
from stoctave.playback import AudioEngine, Gst
from stoctave.updates import installed_version

app = QApplication([])
app.setStyle("Fusion")
Gst.init(None)
with tempfile.TemporaryDirectory() as directory:
    sink = Gst.ElementFactory.make("fakesink")
    sink.set_property("sync", True)
    window = Window(Catalog(directory), AudioEngine(sink))
    window.show()
    app.processEvents()
    window.grab()
    print(f"Version {installed_version()} first offscreen frame {(time.monotonic()-start)*1000:.1f} ms")
    print(f"Peak RSS through first frame {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss} KiB")
    for plugin in ("wavparse", "flacdec", "vorbisdec", "opusdec", "souphttpsrc", "equalizer-10bands",
                   "avdec_aac", "avdec_ape", "avdec_wmav2"):
        print(plugin, AudioEngine.supports(plugin))
    sync = ListenSync(window)
    assert not sync.routes and not sync.timer.isActive()
    fixture = Path(directory, "sample.wav")
    with wave.open(str(fixture), "wb") as audio:
        audio.setparams((1, 2, 44100, 0, "NONE", ""))
        audio.writeframes(bytes(44100 * 4))
    window.import_paths([str(fixture)])
    deadline = time.monotonic() + 12
    while window.scan_thread and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    track, = window.db.tracks()
    window.play_track(track.id)
    while window.position < 400 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert window.position >= 400, "Offline WAV playback did not advance"
    window.quit_player()
    print("Offline import and playback passed")

if len(sys.argv) > 1:
    from stoctave.server_credentials import password_for
    from stoctave.library import MusicServer
    fixtures = Path(sys.argv[1])
    expected = {"wav", "flac", "ogg", "opus", "m4a", "mp3"}
    files = [f for f in fixtures.iterdir() if f.suffix[1:] in expected]
    assert {f.suffix[1:] for f in files} == expected
    with tempfile.TemporaryDirectory() as directory:
        sink = Gst.ElementFactory.make("fakesink")
        sink.set_property("sync", True)
        window = Window(Catalog(directory), AudioEngine(sink))
        window.show()
        assert window.mpris and window.mpris.ready.wait(6), "MPRIS bus name unavailable"
        print("MPRIS session name acquired")
        for source in files:
            window.import_paths([str(source)])
            deadline = time.monotonic() + 12
            while window.scan_thread and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
            key, = window.db.file_track_ids(str(source))
            window.play_track(key)
            while window.position < 300 and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
            assert window.position >= 300, source.suffix
            print("Offline decoder passed", source.suffix, window.position)
        assert password_for(MusicServer("fixture", "Fixture", "https://example.invalid", "fixture")) is None
        print("Absent credential store degrades to session-only sign-in")
        window.quit_player()
