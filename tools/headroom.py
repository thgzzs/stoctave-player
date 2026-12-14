"""Measure the actual player signal at a forced integer output conversion."""
from array import array
from math import pi, sin
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import wave

from stoctave.loudness import fallback_gain
from stoctave.playback import AudioEngine, Gst


def capture(path, mode, preamp, boost):
    sink = Gst.ElementFactory.make("appsink")
    sink.set_property("sync", False)
    sink.set_property("emit-signals", True)
    sink.set_property("caps", Gst.Caps.from_string("audio/x-raw,format=S16LE,channels=1,rate=48000"))
    pcm = array("h")

    def receive(output):
        buf = output.emit("pull-sample").get_buffer()
        pcm.frombytes(buf.extract_dup(0, buf.get_size()))
        return Gst.FlowReturn.OK

    sink.connect("new-sample", receive)
    engine = AudioEngine(sink)
    album = mode == "album"
    try:
        engine.configure_dsp(replaygain=bool(mode), album_gain=album, preamp=preamp,
                             bands=[0] * 5 + [boost] + [0] * 4)
        engine.volume(1.0)
        gain = fallback_gain((3, .98, -2, .99, ""), album, preamp) if mode else 0
        assert engine.load(path, gain=gain)
        deadline = monotonic()+6
        while monotonic() < deadline:
            for event, message in engine.poll():
                if event == "error":
                    raise RuntimeError(message)
                if event == "ended":
                    return pcm
            sleep(.005)
        raise TimeoutError()
    finally:
        engine.close()


if __name__ == "__main__":
    Gst.init(None)
    with TemporaryDirectory() as temp:
        path = Path(temp) / "reference.wav"
        original = array("h", [round(32767 * .98 * sin(2 * pi * 947 * i / 48000)) for i in range(48000)])
        with wave.open(str(path), "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", ""))
            out.writeframes(original.tobytes())
        for mode, preamp, eq in [("", 0, 0), ("track", 6, 0), ("track", 6, 6), ("album", 6, 6),
                                 ("track", -9, 6), ("album", -9, 6)]:
            pcm = capture(path, mode, preamp, eq)
            assert len(pcm) == len(original)
            if not mode:
                assert pcm == original
            clipped = sum(v in (-32768, 32767) for v in pcm)
            if preamp < 0:
                assert clipped == 0
            print(mode or "flat", preamp, eq, max(map(abs, pcm)), clipped)
