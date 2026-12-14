"""Capture sample integrity and wall-clock gaps on a clocked GStreamer appsink."""
from array import array
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.parse import urlsplit, parse_qs
import wave

from stoctave.library import MusicServer
from stoctave.navidrome import Subsonic
from stoctave.sources import server_stream

from stoctave.playback import AudioEngine, Gst


class Fixture(SimpleHTTPRequestHandler):
    def do_GET(self):
        target = urlsplit(self.path)
        if target.path == "/rest/ping.view":
            body = b'{"subsonic-response":{"status":"ok","type":"navidrome"}}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if target.path == "/rest/stream.view":
            key = parse_qs(target.query).get("id")
            if key not in (["0"], ["1"]):
                return self.send_error(404)
            if self.server.delay:
                sleep(self.server.delay)
            self.path = "/" + key[0] + ".wav"
        super().do_GET()

    def log_message(self, *_args):
        pass


def check(root, base, left, right, expected):
    sink = Gst.ElementFactory.make("appsink")
    sink.set_property("sync", True)
    sink.set_property("emit-signals", True)
    sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,channels=1"))
    chunks, calls, buffers, resolutions = [], [], [], []
    client = Subsonic(MusicServer("fixture", "Loopback", base, "sample"), "test")

    def capture(output):
        sample = output.emit("pull-sample")
        buf = sample.get_buffer()
        chunks.append((monotonic(), buf.duration/Gst.SECOND, buf.extract_dup(0, buf.get_size())))
        return Gst.FlowReturn.OK

    sink.connect("new-sample", capture)
    engine = AudioEngine(sink)
    ready = Event()
    engine.wake_on_end(ready.set)
    try:
        for i, source in enumerate([left, right]):
            began = monotonic()
            start = len(chunks)
            if source == "cue":
                if i:
                    assert engine.continue_segment(Gst.SECOND // 2, Gst.SECOND)
                else:
                    assert engine.load(root / "full.wav", segment=(0, Gst.SECOND // 2))
            elif source == "server":
                url = server_stream(client, SimpleNamespace(remote_id=str(i)), 0)
                resolutions.append(round((monotonic()-began)*1000, 3))
                began = monotonic()
                assert engine.load_network(url)
            else:
                assert engine.load(root / f"{i}.wav")
            deadline = began + 8
            done = False
            while monotonic() < deadline and not done:
                ready.clear()
                for event, message in engine.poll():
                    if event == "error":
                        raise RuntimeError(message)
                    if event == "ended":
                        done = True
                if engine.buffering:
                    buffers.append(monotonic())
                if not done:
                    ready.wait(.003)
            assert done and len(chunks) > start
            calls.append(round((chunks[start][0]-began)*1000, 2))
            if i:
                before = chunks[start-1]
                gap = (chunks[start][0]-before[0]-before[1])*1000
        data = b"".join(c[2] for c in chunks)
        print(left, right, len(data)//2, "exact", data == expected, "gap ms", round(gap, 2),
              "resolution ms", resolutions, "first buffer ms", calls, "buffering polls", len(buffers), flush=True)
        assert data == expected
    finally:
        engine.close()


def run(folder):
    Gst.init(None)
    rng = Random(17)

    def write(name, rate, pcm):
        with wave.open(str(folder / name), "wb") as f:
            f.setparams((1, 2, rate, 0, "NONE", ""))
            f.writeframes(pcm)

    def noise(rate):
        return array("h", [rng.randint(-12000, 12000) for _ in range(rate//2)]).tobytes()

    a, b = noise(48000), noise(48000)
    write("0.wav", 48000, a)
    write("1.wav", 48000, b)
    write("full.wav", 48000, a+b)
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(Fixture, directory=folder)) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            server.delay = 0
            for left, right in (("cue", "cue"), ("server", "server"), ("local", "server"), ("server", "local")):
                check(folder, base, left, right, a+b)
            server.delay = .075
            print("75 ms per stream request")
            for left, right in (("local", "server"), ("server", "server"), ("server", "local")):
                check(folder, base, left, right, a+b)
            b = noise(44100)
            write("1.wav", 44100, b)
            check(folder, base, "48000", "44100", a+b)
        finally:
            server.shutdown()


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        run(Path(temp))
