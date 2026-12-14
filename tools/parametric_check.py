"""Characterize optional GStreamer filter bandwidth before exposing new controls."""
from array import array
from math import log10, pi, sin
from stoctave.playback import Gst


def response(frequency):
    pipe = Gst.parse_launch("appsrc name=input format=time caps=audio/x-raw,format=F32LE,layout=interleaved,"
                            "channels=1,rate=48000 ! equalizer-nbands num-bands=1 name=eq ! appsink name=out sync=false")
    band = pipe.get_by_name("eq").get_child_by_index(0)
    band.set_property("type", 0)  # peak
    band.set_property("freq", 997.)
    band.set_property("bandwidth", 300.)
    band.set_property("gain", -6.)
    samples = array("f", (.5 * sin(2*pi*frequency*i/48000) for i in range(48000)))
    try:
        pipe.set_state(Gst.State.PLAYING)
        source = pipe.get_by_name("input")
        source.emit("push-buffer", Gst.Buffer.new_wrapped(samples.tobytes()))
        source.emit("end-of-stream")
        sample = pipe.get_by_name("out").emit("try-pull-sample", 2*Gst.SECOND)
        assert sample
        buf = sample.get_buffer()
        result = array("f", buf.extract_dup(0, buf.get_size()))
        assert len(result) == len(samples)
        return 10*log10(sum(x*x for x in result[4096:]) / sum(x*x for x in samples[4096:]))
    finally:
        pipe.set_state(Gst.State.NULL)


if __name__ == "__main__":
    Gst.init(None)
    for hz in (119, 997, 3770):
        gain = response(hz)
        print(hz, round(gain, 3))
        assert abs(gain + (6 if hz == 997 else 0)) < .25
